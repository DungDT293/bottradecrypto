"""
In-Sample (2021-11 -> 2024-06) Trend-Following Refinement:
Tests causal filters (ADX, Volume surge, 1D EMA50 alignment, 1D Donchian, exit breathing room)
on $5,000 fixed capital (1.5% = $75/trade, max 3 slots -> max 4.5% correlated risk).
OOS (2024-07 -> 2026-12) remains strictly untouched.
"""

import bisect
import datetime
import sys
import time
from pathlib import Path

CUR_SCRATCH = Path(r"C:\Users\Admin\.gemini\antigravity\brain\b36a7952-7554-4de1-b206-08e4a3e6f1f3\scratch")
OLD_SCRATCH = Path(r"C:\Users\Admin\.gemini\antigravity\brain\892fef53-13ba-4f16-b79f-a9e279f40774\scratch")
sys.path.insert(0, str(OLD_SCRATCH))
sys.path.insert(0, str(CUR_SCRATCH))

import backtest_5y as b5
from research_real_alpha import IS_END_MS, atr_series, ema_series, get_btc_ctx, run_strategy


def adx_series(highs, lows, closes, period=14):
    n = len(closes)
    out = [20.0] * n
    if n < period * 2 + 2:
        return out
    tr = [0.0] * n
    pdm = [0.0] * n
    ndm = [0.0] * n
    for i in range(1, n):
        tr[i] = max(highs[i] - lows[i], abs(highs[i] - closes[i - 1]), abs(lows[i] - closes[i - 1]))
        up = highs[i] - highs[i - 1]
        dn = lows[i - 1] - lows[i]
        pdm[i] = up if (up > dn and up > 0) else 0.0
        ndm[i] = dn if (dn > up and dn > 0) else 0.0
    atr_s = sum(tr[1 : period + 1])
    p_s = sum(pdm[1 : period + 1])
    n_s = sum(ndm[1 : period + 1])
    dx_list = []
    for i in range(period + 1, n):
        atr_s = atr_s - (atr_s / period) + tr[i]
        p_s = p_s - (p_s / period) + pdm[i]
        n_s = n_s - (n_s / period) + ndm[i]
        pdi = 100.0 * p_s / max(1e-9, atr_s)
        ndi = 100.0 * n_s / max(1e-9, atr_s)
        dx = 100.0 * abs(pdi - ndi) / max(1e-9, pdi + ndi)
        dx_list.append(dx)
        if len(dx_list) == period:
            out[i] = sum(dx_list) / period
        elif len(dx_list) > period:
            out[i] = (out[i - 1] * (period - 1) + dx) / period
    return out


def precompute_rich(idx_4h, idx_1d):
    f4, f1d = {}, {}
    for sym, (t4, k4) in idx_4h.items():
        h = [float(k[2]) for k in k4]
        l = [float(k[3]) for k in k4]
        c = [float(k[4]) for k in k4]
        v = [float(k[5]) for k in k4]
        e20 = ema_series(c, 20)
        e50 = ema_series(c, 50)
        e200 = ema_series(c, 200)
        atr = atr_series(h, l, c, 14)
        adx = adx_series(h, l, c, 14)
        vma20 = [sum(v[max(0, i - 20):i]) / max(1, min(20, i)) if i > 0 else v[0] for i in range(len(v))]
        ret7 = [0.0] * len(c)
        ret14 = [0.0] * len(c)
        for i in range(85, len(c)):
            vol = max(0.005, atr[i] / max(1e-9, c[i]))
            ret7[i] = ((c[i] - c[i - 42]) / max(1e-9, c[i - 42])) / vol
            ret14[i] = ((c[i] - c[i - 84]) / max(1e-9, c[i - 84])) / vol
        f4[sym] = {
            "t": t4, "h": h, "l": l, "c": c, "v": v, "vma20": vma20,
            "e20": e20, "e50": e50, "e200": e200, "atr": atr, "adx": adx,
            "ret7": ret7, "ret14": ret14,
        }
    for sym, (td, kd) in idx_1d.items():
        h = [float(k[2]) for k in kd]
        l = [float(k[3]) for k in kd]
        c = [float(k[4]) for k in kd]
        e20 = ema_series(c, 20)
        e50 = ema_series(c, 50)
        e200 = ema_series(c, 200)
        atr = atr_series(h, l, c, 14)
        f1d[sym] = {"t": td, "h": h, "l": l, "c": c, "e20": e20, "e50": e50, "e200": e200, "atr": atr}
    return f4, f1d


def sig_trend_v2(
    ts, f4, f1d, symbols,
    lookback=20, min_adx=0.0, min_vol_r=0.0,
    require_coin_1d=False, require_btc_1d=False, require_btc_4h=True,
    rs_top_pct=1.0, sl_atr_mult=2.5, allow_btc=False,
):
    btc = get_btc_ctx(ts, f4, f1d)
    if not btc:
        return []
    ranked = []
    for sym in symbols:
        if not allow_btc and sym == "BTCUSDT":
            continue
        d = f4[sym]
        i = bisect.bisect_right(d["t"], ts) - 1
        if i < max(200, lookback + 2):
            continue
        ranked.append((d["ret14"][i], sym, i))
    if len(ranked) < 6:
        return []
    ranked.sort()
    n = len(ranked)
    if rs_top_pct < 1.0:
        cut = max(1, int(n * rs_top_pct))
        top_syms = {sym for _, sym, _ in ranked[-cut:]}
        bot_syms = {sym for _, sym, _ in ranked[:cut]}
    else:
        top_syms = bot_syms = {sym for _, sym, _ in ranked}

    out = []
    for _, sym, i in ranked:
        d = f4[sym]
        c, e20, e50, atr, adx = d["c"][i], d["e20"][i], d["e50"][i], d["atr"][i], d["adx"][i]
        vol_r = d["v"][i] / max(1e-9, d["vma20"][i])
        if c <= 0 or atr <= 0 or adx < min_adx or vol_r < min_vol_r:
            continue
        d1 = f1d[sym]
        id1 = bisect.bisect_right(d1["t"], ts) - 1
        coin_1d_bull = id1 >= 50 and d1["c"][id1] > d1["e50"][id1]
        coin_1d_bear = id1 >= 50 and d1["c"][id1] < d1["e50"][id1]

        hi_n = max(d["h"][i - lookback : i])
        lo_n = min(d["l"][i - lookback : i])
        sl_pct = min(0.08, max(0.025, (sl_atr_mult * atr) / c))

        long_ok = (
            sym in top_syms
            and c > hi_n and c > e50 and e20 > e50
            and (not require_btc_4h or btc["bull_4h"])
            and (not require_btc_1d or btc["bull_1d"])
            and (not require_coin_1d or coin_1d_bull)
        )
        short_ok = (
            sym in bot_syms
            and c < lo_n and c < e50 and e20 < e50
            and (not require_btc_4h or btc["bear_4h"])
            and (not require_btc_1d or btc["bear_1d"])
            and (not require_coin_1d or coin_1d_bear)
        )
        if long_ok:
            out.append({"symbol": sym, "side": "LONG", "sl_dist_pct": sl_pct, "atr_4h": atr, "score": d["ret14"][i]})
        elif short_ok:
            out.append({"symbol": sym, "side": "SHORT", "sl_dist_pct": sl_pct, "atr_4h": atr, "score": -d["ret14"][i]})
    out.sort(key=lambda x: x["score"], reverse=True)
    return out


def main():
    t0 = time.time()
    data_1h, idx_1h, idx_4h, _, idx_1d = b5.load_or_download()
    sim_ts = idx_1h["BTCUSDT"][0][200:]
    f4, f1d = precompute_rich(idx_4h, idx_1d)

    print("=== IN-SAMPLE REFINEMENT (2021-11 -> 2024-06) | $5,000 Fixed | $75/trade (1.5%) ===")
    run_strategy(data_1h, sim_ts, f4, f1d, b5.SYMBOLS, "T1. Donch20 + NoBE + Trail 3.5 ATR",
                 lambda ts, a, b, s: sig_trend_v2(ts, a, b, s, 20, 0, 0, False, False, True, 1.0, 2.5),
                 risk_usd=75.0, tp1_r=None, trail_atr_mult=3.5, breakeven_at_r=None)

    run_strategy(data_1h, sim_ts, f4, f1d, b5.SYMBOLS, "T2. Donch20 + ADX>=22 + Trail 3.5 ATR",
                 lambda ts, a, b, s: sig_trend_v2(ts, a, b, s, 20, 22.0, 0, False, False, True, 1.0, 2.5),
                 risk_usd=75.0, tp1_r=None, trail_atr_mult=3.5, breakeven_at_r=None)

    run_strategy(data_1h, sim_ts, f4, f1d, b5.SYMBOLS, "T3. Donch20 + Vol>=1.3x + Trail 3.5 ATR",
                 lambda ts, a, b, s: sig_trend_v2(ts, a, b, s, 20, 0, 1.3, False, False, True, 1.0, 2.5),
                 risk_usd=75.0, tp1_r=None, trail_atr_mult=3.5, breakeven_at_r=None)

    run_strategy(data_1h, sim_ts, f4, f1d, b5.SYMBOLS, "T4. Donch20 + Coin1D + Trail 3.5 ATR",
                 lambda ts, a, b, s: sig_trend_v2(ts, a, b, s, 20, 0, 0, True, False, True, 1.0, 2.5),
                 risk_usd=75.0, tp1_r=None, trail_atr_mult=3.5, breakeven_at_r=None)

    run_strategy(data_1h, sim_ts, f4, f1d, b5.SYMBOLS, "T5. Donch20 + Coin1D + Vol>=1.2 + Trail 3.5",
                 lambda ts, a, b, s: sig_trend_v2(ts, a, b, s, 20, 0, 1.2, True, False, True, 1.0, 2.5),
                 risk_usd=75.0, tp1_r=None, trail_atr_mult=3.5, breakeven_at_r=None)

    run_strategy(data_1h, sim_ts, f4, f1d, b5.SYMBOLS, "T6. Donch30 + Coin1D + Trail 4.0 ATR",
                 lambda ts, a, b, s: sig_trend_v2(ts, a, b, s, 30, 0, 0, True, False, True, 1.0, 2.5),
                 risk_usd=75.0, tp1_r=None, trail_atr_mult=4.0, breakeven_at_r=None)

    run_strategy(data_1h, sim_ts, f4, f1d, b5.SYMBOLS, "T7. Donch20 + Coin1D + RS30% + Trail 3.5 ATR",
                 lambda ts, a, b, s: sig_trend_v2(ts, a, b, s, 20, 0, 0, True, False, True, 0.30, 2.5),
                 risk_usd=75.0, tp1_r=None, trail_atr_mult=3.5, breakeven_at_r=None)

    run_strategy(data_1h, sim_ts, f4, f1d, b5.SYMBOLS, "T8. Donch20 + NoBTC4H + Coin1D + Trail 3.5",
                 lambda ts, a, b, s: sig_trend_v2(ts, a, b, s, 20, 0, 0, True, False, False, 1.0, 2.5, allow_btc=True),
                 risk_usd=75.0, tp1_r=None, trail_atr_mult=3.5, breakeven_at_r=None)

    print(f"\nDone in {time.time()-t0:.1f}s.")


if __name__ == "__main__":
    main()
