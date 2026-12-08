"""
Principled Strategy Research on In-Sample (2021-11 -> 2024-06) ONLY.
OOS (2024-07 -> 2026-12) is strictly untouched until a candidate passes IS criteria:
  PF >= 1.15, N >= 250, Net > 0, MaxDD < $1,750 (35% of $5,000).
All simulations use:
  - Zero lookahead (closed candles <= ts, entry at next 1H bar open + 0.05% slippage + 0.05% taker fee)
  - Taker 0.05% + 0.05% slippage on SL/Trailing/Time-Stop; Maker 0.02% on Limit TPs
  - $5,000 fixed capital, 2.0% ($100) risk per trade, max 3-4 concurrent slots.
"""

import bisect
import datetime
import math
import pickle
import sys
import time
from pathlib import Path

OLD_SCRATCH = Path(r"C:\Users\Admin\.gemini\antigravity\brain\892fef53-13ba-4f16-b79f-a9e279f40774\scratch")
sys.path.insert(0, str(OLD_SCRATCH))
import backtest_5y as b5

IS_END_MS = int(datetime.datetime(2024, 7, 1, tzinfo=datetime.timezone.utc).timestamp() * 1000)


def ema_series(vals, period):
    out = [0.0] * len(vals)
    if not vals:
        return out
    k = 2.0 / (period + 1.0)
    out[0] = vals[0]
    for i in range(1, len(vals)):
        out[i] = vals[i] * k + out[i - 1] * (1.0 - k)
    return out


def atr_series(highs, lows, closes, period=14):
    n = len(closes)
    out = [0.0] * n
    if n < 2:
        return out
    trs = [highs[0] - lows[0]]
    for i in range(1, n):
        trs.append(max(highs[i] - lows[i], abs(highs[i] - closes[i - 1]), abs(lows[i] - closes[i - 1])))
    out[0] = trs[0]
    for i in range(1, n):
        if i < period:
            out[i] = sum(trs[: i + 1]) / (i + 1)
        else:
            out[i] = (out[i - 1] * (period - 1) + trs[i]) / period
    return out


def rsi_series(closes, period=14):
    n = len(closes)
    out = [50.0] * n
    if n <= period:
        return out
    gains = [0.0] * n
    losses = [0.0] * n
    for i in range(1, n):
        d = closes[i] - closes[i - 1]
        gains[i] = max(0.0, d)
        losses[i] = max(0.0, -d)
    ag = sum(gains[1 : period + 1]) / period
    al = sum(losses[1 : period + 1]) / period
    out[period] = 100.0 if al == 0 else 100.0 - 100.0 / (1.0 + ag / al)
    for i in range(period + 1, n):
        ag = (ag * (period - 1) + gains[i]) / period
        al = (al * (period - 1) + losses[i]) / period
        out[i] = 100.0 if al == 0 else 100.0 - 100.0 / (1.0 + ag / al)
    return out


def precompute_4h_1d(idx_4h, idx_1d):
    """Precompute fast causal 4H and 1D indicator arrays for all 18 symbols."""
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
        rsi = rsi_series(c, 14)
        # 7d (42 bars) and 14d (84 bars) vol-adj return
        ret7 = [0.0] * len(c)
        ret14 = [0.0] * len(c)
        for i in range(85, len(c)):
            r7 = (c[i] - c[i - 42]) / max(1e-9, c[i - 42])
            r14 = (c[i] - c[i - 84]) / max(1e-9, c[i - 84])
            vol = max(0.005, atr[i] / max(1e-9, c[i]))
            ret7[i] = r7 / vol
            ret14[i] = r14 / vol
        f4[sym] = {"t": t4, "h": h, "l": l, "c": c, "v": v, "e20": e20, "e50": e50, "e200": e200, "atr": atr, "rsi": rsi, "ret7": ret7, "ret14": ret14}

    for sym, (td, kd) in idx_1d.items():
        c = [float(k[4]) for k in kd]
        e50 = ema_series(c, 50)
        e200 = ema_series(c, 200)
        f1d[sym] = {"t": td, "c": c, "e50": e50, "e200": e200}
    return f4, f1d


def run_strategy(
    data_1h, sim_ts, f4, f1d, symbols, label,
    signal_fn, max_slots=3, risk_usd=100.0,
    tp1_r=None, tp1_w=0.50, tp2_r=None,
    trail_atr_mult=None, breakeven_at_r=None, time_stop_h=None,
    start_ms=0, end_ms=IS_END_MS,
):
    maker_fee = 0.0002
    taker_fee = 0.0005
    slip = 0.0005
    start_cap = 5000.0
    equity = start_cap
    peak_eq = equity
    max_dd_usd = 0.0
    open_pos = []
    closed = []

    ts_list = [ts for ts in sim_ts if start_ms <= ts < end_ms]
    scan_set = set(ts_list[::4])  # 4H close scan

    for ts in ts_list:
        # 1. Manage open positions on 1H bar
        still_open = []
        for pos in open_pos:
            pos["age_h"] += 1
            bar = data_1h[pos["symbol"]].get(ts)
            if bar is None:
                still_open.append(pos)
                continue
            hi, lo, cl = float(bar[2]), float(bar[3]), float(bar[4])
            side, entry, sl, sl_dist = pos["side"], pos["entry"], pos["sl"], pos["sl_dist"]

            # Update highest/lowest since entry for Chandelier trailing
            pos["max_hi"] = max(pos["max_hi"], hi)
            pos["min_lo"] = min(pos["min_lo"], lo)

            # Check SL hit first (worst-case intrabar)
            if (lo <= sl) if side == "LONG" else (hi >= sl):
                sl_ex = sl * (1.0 - slip) if side == "LONG" else sl * (1.0 + slip)
                pnl_r = ((sl_ex - entry) / sl_dist) if side == "LONG" else ((entry - sl_ex) / sl_dist)
                g = pos["rem_w"] * pos["risk_usd"] * pnl_r - pos["notional"] * pos["rem_w"] * taker_fee
                pos["realized"] += g
                equity += g
                closed.append(pos)
                continue

            # Optional TP1
            if tp1_r is not None and not pos["tp1_hit"]:
                tp1_px = entry + sl_dist * tp1_r if side == "LONG" else entry - sl_dist * tp1_r
                if (hi >= tp1_px) if side == "LONG" else (lo <= tp1_px):
                    w = min(tp1_w, pos["rem_w"])
                    g = w * pos["risk_usd"] * tp1_r - pos["notional"] * w * maker_fee
                    pos["realized"] += g
                    equity += g
                    pos["rem_w"] -= w
                    pos["tp1_hit"] = True
                    if pos["rem_w"] <= 1e-6:
                        closed.append(pos)
                        continue

            # Optional TP2 (full exit if no trailing)
            if tp2_r is not None and pos["tp1_hit"]:
                tp2_px = entry + sl_dist * tp2_r if side == "LONG" else entry - sl_dist * tp2_r
                if (hi >= tp2_px) if side == "LONG" else (lo <= tp2_px):
                    w = pos["rem_w"]
                    g = w * pos["risk_usd"] * tp2_r - pos["notional"] * w * maker_fee
                    pos["realized"] += g
                    equity += g
                    closed.append(pos)
                    continue

            # Breakeven trigger
            if breakeven_at_r is not None and not pos["be_active"]:
                fav_r = ((hi - entry) / sl_dist) if side == "LONG" else ((entry - lo) / sl_dist)
                if fav_r >= breakeven_at_r:
                    be_p = entry * (1.0015 if side == "LONG" else 0.9985)
                    if (side == "LONG" and be_p > pos["sl"]) or (side == "SHORT" and be_p < pos["sl"]):
                        pos["sl"] = be_p
                        pos["be_active"] = True

            # Chandelier / ATR Trailing (only activates once in profit >= 1.0R or after TP1)
            if trail_atr_mult is not None and (pos["tp1_hit"] or ((pos["max_hi"] - entry) / sl_dist >= 1.0 if side == "LONG" else (entry - pos["min_lo"]) / sl_dist >= 1.0)):
                # Use entry-time 4H ATR for trailing distance
                t_dist = pos["atr_4h"] * trail_atr_mult
                if side == "LONG":
                    cand_sl = pos["max_hi"] - t_dist
                    if cand_sl > pos["sl"]:
                        pos["sl"] = cand_sl
                else:
                    cand_sl = pos["min_lo"] + t_dist
                    if cand_sl < pos["sl"]:
                        pos["sl"] = cand_sl

            # Optional Time-Stop
            if time_stop_h is not None and pos["age_h"] >= time_stop_h:
                cl_ex = cl * (1.0 - slip) if side == "LONG" else cl * (1.0 + slip)
                pnl_r = ((cl_ex - entry) / sl_dist) if side == "LONG" else ((entry - cl_ex) / sl_dist)
                g = pos["rem_w"] * pos["risk_usd"] * pnl_r - pos["notional"] * pos["rem_w"] * taker_fee
                pos["realized"] += g
                equity += g
                closed.append(pos)
                continue

            still_open.append(pos)
        open_pos = still_open

        # Mark-to-market DD
        cur_eq = equity
        for pos in open_pos:
            bar = data_1h[pos["symbol"]].get(ts)
            if bar is not None:
                cl = float(bar[4])
                pnl_r = ((cl - pos["entry"]) / pos["sl_dist"]) if pos["side"] == "LONG" else ((pos["entry"] - cl) / pos["sl_dist"])
                cur_eq += pos["rem_w"] * pos["risk_usd"] * pnl_r
        if cur_eq >= peak_eq:
            peak_eq = cur_eq
        else:
            max_dd_usd = max(max_dd_usd, peak_eq - cur_eq)

        # 2. Check new signals at 4H bar close -> enter at current 1H bar open `ts` (which is right after 4H close <= ts)
        if ts in scan_set and len(open_pos) < max_slots:
            open_syms = {p["symbol"] for p in open_pos}
            sigs = signal_fn(ts, f4, f1d, symbols)
            for s in sigs:
                if len(open_pos) >= max_slots:
                    break
                sym = s["symbol"]
                if sym in open_syms:
                    continue
                bar = data_1h[sym].get(ts)
                if bar is None:
                    continue
                side = s["side"]
                raw_open = float(bar[1])
                entry = raw_open * (1.0 + slip) if side == "LONG" else raw_open * (1.0 - slip)
                sl_dist = s["sl_dist_pct"] * entry
                sl = entry - sl_dist if side == "LONG" else entry + sl_dist
                notional = risk_usd / s["sl_dist_pct"]
                fee = notional * taker_fee
                equity -= fee
                open_pos.append({
                    "symbol": sym, "side": side, "entry": entry, "sl": sl, "sl_dist": sl_dist,
                    "atr_4h": s["atr_4h"], "risk_usd": risk_usd, "notional": notional,
                    "rem_w": 1.0, "tp1_hit": False, "be_active": False, "age_h": 0,
                    "realized": -fee, "max_hi": entry, "min_lo": entry,
                })
                open_syms.add(sym)

    wins = [t for t in closed if t["realized"] > 0]
    losses = [t for t in closed if t["realized"] < 0]
    gw = sum(t["realized"] for t in wins)
    gl = abs(sum(t["realized"] for t in losses))
    pf = gw / gl if gl > 0 else 99.9
    wr = len(wins) / max(1, len(closed)) * 100.0
    net = equity - start_cap
    avg_r = (net / risk_usd / max(1, len(closed)))
    print(f"{label:<50} | N={len(closed):>4} | WR={wr:>5.1f}% | PF={pf:>4.2f} | AvgR={avg_r:>+.3f}R | Net=${net:>+8.2f} | MaxDD=${max_dd_usd:>7.2f}")


def get_btc_ctx(ts, f4, f1d):
    bd = f4["BTCUSDT"]
    i4 = bisect.bisect_right(bd["t"], ts) - 1
    if i4 < 200:
        return None
    b1d = f1d["BTCUSDT"]
    id1 = bisect.bisect_right(b1d["t"], ts) - 1
    c4, e20, e50, e200 = bd["c"][i4], bd["e20"][i4], bd["e50"][i4], bd["e200"][i4]
    bull_4h = c4 > e20 and e20 > e50
    bear_4h = c4 < e20 and e20 < e50
    bull_1d = id1 >= 200 and b1d["c"][id1] > b1d["e200"][id1]
    bear_1d = id1 >= 200 and b1d["c"][id1] < b1d["e200"][id1]
    return {"bull_4h": bull_4h, "bear_4h": bear_4h, "bull_1d": bull_1d, "bear_1d": bear_1d}


# --- HYPOTHESIS A: Cross-Sectional Momentum + 4H Trend Breakout (Market Entry, Chandelier Trail) ---
def sig_rs_trend_breakout(ts, f4, f1d, symbols, lookback=20, allow_btc=False, require_1d=True):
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
    if len(ranked) < 8:
        return []
    ranked.sort()
    n = len(ranked)
    top_syms = {sym for _, sym, _ in ranked[int(n * 0.75):]}
    bot_syms = {sym for _, sym, _ in ranked[:max(1, int(n * 0.25))]}

    out = []
    for _, sym, i in ranked:
        d = f4[sym]
        c, e20, e50, atr = d["c"][i], d["e20"][i], d["e50"][i], d["atr"][i]
        if c <= 0 or atr <= 0:
            continue
        hi_n = max(d["h"][i - lookback : i])
        lo_n = min(d["l"][i - lookback : i])
        sl_pct = min(0.08, max(0.025, (2.2 * atr) / c))
        if sym in top_syms and btc["bull_4h"] and (not require_1d or btc["bull_1d"]) and c > hi_n and e20 > e50:
            out.append({"symbol": sym, "side": "LONG", "sl_dist_pct": sl_pct, "atr_4h": atr, "score": d["ret14"][i]})
        elif sym in bot_syms and btc["bear_4h"] and (not require_1d or btc["bear_1d"]) and c < lo_n and e20 < e50:
            out.append({"symbol": sym, "side": "SHORT", "sl_dist_pct": sl_pct, "atr_4h": atr, "score": -d["ret14"][i]})
    out.sort(key=lambda x: x["score"], reverse=True)
    return out


# --- HYPOTHESIS B: 4H Pure Donchian20/40 Trend Following (No RS Filter, Every Coin, Market Entry) ---
def sig_pure_donchian(ts, f4, f1d, symbols, lookback=20, btc_filter=True):
    btc = get_btc_ctx(ts, f4, f1d)
    if not btc:
        return []
    out = []
    for sym in symbols:
        if sym == "BTCUSDT":
            continue
        d = f4[sym]
        i = bisect.bisect_right(d["t"], ts) - 1
        if i < max(200, lookback + 2):
            continue
        c, e50, atr = d["c"][i], d["e50"][i], d["atr"][i]
        if c <= 0 or atr <= 0:
            continue
        hi_n = max(d["h"][i - lookback : i])
        lo_n = min(d["l"][i - lookback : i])
        sl_pct = min(0.08, max(0.025, (2.5 * atr) / c))
        if c > hi_n and c > e50 and (not btc_filter or btc["bull_4h"]):
            out.append({"symbol": sym, "side": "LONG", "sl_dist_pct": sl_pct, "atr_4h": atr, "score": abs(d["ret7"][i])})
        elif c < lo_n and c < e50 and (not btc_filter or btc["bear_4h"]):
            out.append({"symbol": sym, "side": "SHORT", "sl_dist_pct": sl_pct, "atr_4h": atr, "score": abs(d["ret7"][i])})
    out.sort(key=lambda x: x["score"], reverse=True)
    return out


# --- HYPOTHESIS C: 4H Pullback-Recovery (Oversold bounce in 1D/4H trend, Market Entry) ---
def sig_trend_pullback_recovery(ts, f4, f1d, symbols):
    btc = get_btc_ctx(ts, f4, f1d)
    if not btc:
        return []
    out = []
    for sym in symbols:
        if sym == "BTCUSDT":
            continue
        d = f4[sym]
        i = bisect.bisect_right(d["t"], ts) - 1
        if i < 200:
            continue
        c, prev_c = d["c"][i], d["c"][i - 1]
        e20, e50, e200, atr, rsi = d["e20"][i], d["e50"][i], d["e200"][i], d["atr"][i], d["rsi"][i]
        if c <= 0 or atr <= 0:
            continue
        sl_pct = min(0.06, max(0.025, (2.0 * atr) / c))
        # Uptrend (price > EMA200 & EMA50), pulled back to EMA20/50 and bouncing (close > prev_close, RSI 38-55)
        if btc["bull_1d"] and c > e200 and e50 > e200 and d["l"][i - 1] <= e20 * 1.005 and c > prev_c and 35 <= rsi <= 58:
            out.append({"symbol": sym, "side": "LONG", "sl_dist_pct": sl_pct, "atr_4h": atr, "score": d["ret14"][i]})
        elif btc["bear_1d"] and c < e200 and e50 < e200 and d["h"][i - 1] >= e20 * 0.995 and c < prev_c and 42 <= rsi <= 65:
            out.append({"symbol": sym, "side": "SHORT", "sl_dist_pct": sl_pct, "atr_4h": atr, "score": -d["ret14"][i]})
    out.sort(key=lambda x: x["score"], reverse=True)
    return out


# --- HYPOTHESIS D: Mean-Reversion Extreme Stretch (4H RSI < 28 / > 72 + Z-stretch from EMA20) ---
def sig_mean_reversion_extreme(ts, f4, f1d, symbols):
    out = []
    for sym in symbols:
        d = f4[sym]
        i = bisect.bisect_right(d["t"], ts) - 1
        if i < 200:
            continue
        c, prev_c, e20, atr, rsi = d["c"][i], d["c"][i - 1], d["e20"][i], d["atr"][i], d["rsi"][i]
        if c <= 0 or atr <= 0:
            continue
        stretch = (c - e20) / atr
        sl_pct = min(0.06, max(0.025, (2.0 * atr) / c))
        if stretch <= -2.2 and rsi <= 30.0 and c > d["l"][i] + 0.3 * (d["h"][i] - d["l"][i]):
            out.append({"symbol": sym, "side": "LONG", "sl_dist_pct": sl_pct, "atr_4h": atr, "score": -stretch})
        elif stretch >= 2.2 and rsi >= 70.0 and c < d["h"][i] - 0.3 * (d["h"][i] - d["l"][i]):
            out.append({"symbol": sym, "side": "SHORT", "sl_dist_pct": sl_pct, "atr_4h": atr, "score": stretch})
    out.sort(key=lambda x: x["score"], reverse=True)
    return out


def main():
    t0 = time.time()
    data_1h, idx_1h, idx_4h, _, idx_1d = b5.load_or_download()
    sim_ts = idx_1h["BTCUSDT"][0][200:]
    f4, f1d = precompute_4h_1d(idx_4h, idx_1d)

    print("=== IN-SAMPLE RESEARCH (2021-11 -> 2024-06) | $5,000 Fixed | $100/trade (2%) ===")
    print("Target: PF >= 1.15, N >= 250, Net > 0, MaxDD < $1,750\n")

    run_strategy(data_1h, sim_ts, f4, f1d, b5.SYMBOLS, "A1. RS25% + Donch20 4H + 1D + Trail 3.0 ATR",
                 lambda ts, a, b, s: sig_rs_trend_breakout(ts, a, b, s, 20, False, True),
                 tp1_r=2.0, tp1_w=0.35, trail_atr_mult=3.0, breakeven_at_r=1.0)
    run_strategy(data_1h, sim_ts, f4, f1d, b5.SYMBOLS, "A2. RS25% + Donch40 4H + 1D + Trail 3.5 ATR",
                 lambda ts, a, b, s: sig_rs_trend_breakout(ts, a, b, s, 40, False, True),
                 tp1_r=2.0, tp1_w=0.35, trail_atr_mult=3.5, breakeven_at_r=1.0)
    run_strategy(data_1h, sim_ts, f4, f1d, b5.SYMBOLS, "A3. RS25% + Donch20 4H (No1D) + Trail 3.0 ATR",
                 lambda ts, a, b, s: sig_rs_trend_breakout(ts, a, b, s, 20, False, False),
                 tp1_r=2.0, tp1_w=0.35, trail_atr_mult=3.0, breakeven_at_r=1.0)

    run_strategy(data_1h, sim_ts, f4, f1d, b5.SYMBOLS, "B1. Pure Donch20 4H (All Alts) + Trail 3.0 ATR",
                 lambda ts, a, b, s: sig_pure_donchian(ts, a, b, s, 20, True),
                 tp1_r=2.0, tp1_w=0.35, trail_atr_mult=3.0, breakeven_at_r=1.0)
    run_strategy(data_1h, sim_ts, f4, f1d, b5.SYMBOLS, "B2. Pure Donch40 4H (All Alts) + Trail 3.5 ATR",
                 lambda ts, a, b, s: sig_pure_donchian(ts, a, b, s, 40, True),
                 tp1_r=None, trail_atr_mult=3.5, breakeven_at_r=1.2)
    run_strategy(data_1h, sim_ts, f4, f1d, b5.SYMBOLS, "B3. Pure Donch40 4H (No BTC filt) + Trail 3.5",
                 lambda ts, a, b, s: sig_pure_donchian(ts, a, b, s, 40, False),
                 tp1_r=None, trail_atr_mult=3.5, breakeven_at_r=1.2)

    run_strategy(data_1h, sim_ts, f4, f1d, b5.SYMBOLS, "C1. 4H Pullback-Bounce in 1D Trend (TP 1.5/3.0)",
                 sig_trend_pullback_recovery,
                 tp1_r=1.5, tp1_w=0.50, tp2_r=3.0, breakeven_at_r=1.0)
    run_strategy(data_1h, sim_ts, f4, f1d, b5.SYMBOLS, "C2. 4H Pullback-Bounce + Trail 3.0 ATR",
                 sig_trend_pullback_recovery,
                 tp1_r=1.5, tp1_w=0.40, trail_atr_mult=3.0, breakeven_at_r=0.8)

    run_strategy(data_1h, sim_ts, f4, f1d, b5.SYMBOLS, "D1. Mean-Rev Extreme Stretch (TP 1.2/2.2, TS48)",
                 sig_mean_reversion_extreme,
                 tp1_r=1.2, tp1_w=0.50, tp2_r=2.2, breakeven_at_r=0.8, time_stop_h=48)
    run_strategy(data_1h, sim_ts, f4, f1d, b5.SYMBOLS, "D2. Mean-Rev Extreme Stretch (Fixed 1.5R TP)",
                 sig_mean_reversion_extreme,
                 tp1_r=1.5, tp1_w=1.0, time_stop_h=48)

    print(f"\nDone in {time.time()-t0:.1f}s.")


if __name__ == "__main__":
    main()
