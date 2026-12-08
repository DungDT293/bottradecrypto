"""
In-Sample (2021-11 -> 2024-06) Stability & Risk-Sizing Check around T1 (Pure Donchian Trend Following).
OOS (2024-07 -> 2026-12) is STILL NOT TOUCHED.
"""

import bisect
import sys
import time
from pathlib import Path

CUR_SCRATCH = Path(r"C:\Users\Admin\.gemini\antigravity\brain\b36a7952-7554-4de1-b206-08e4a3e6f1f3\scratch")
OLD_SCRATCH = Path(r"C:\Users\Admin\.gemini\antigravity\brain\892fef53-13ba-4f16-b79f-a9e279f40774\scratch")
sys.path.insert(0, str(OLD_SCRATCH))
sys.path.insert(0, str(CUR_SCRATCH))

import backtest_5y as b5
from research_real_alpha import IS_END_MS, run_strategy
from research_trend_v2 import precompute_rich, sig_trend_v2


def sig_1d_donchian(ts, f4, f1d, symbols, lookback_1d=10, sl_atr_mult=2.0):
    """Daily Donchian breakout (10d/14d) aligned with BTC 4H/1D trend, checked on 4H close."""
    bd = f4["BTCUSDT"]
    i4_b = bisect.bisect_right(bd["t"], ts) - 1
    if i4_b < 200:
        return []
    btc_bull = bd["c"][i4_b] > bd["e20"][i4_b] and bd["e20"][i4_b] > bd["e50"][i4_b]
    btc_bear = bd["c"][i4_b] < bd["e20"][i4_b] and bd["e20"][i4_b] < bd["e50"][i4_b]
    out = []
    for sym in symbols:
        if sym == "BTCUSDT":
            continue
        d1 = f1d[sym]
        id1 = bisect.bisect_right(d1["t"], ts) - 1
        d4 = f4[sym]
        i4 = bisect.bisect_right(d4["t"], ts) - 1
        if id1 < max(50, lookback_1d + 2) or i4 < 200:
            continue
        c = d4["c"][i4]
        atr_1d = d1["atr"][id1]
        atr_4h = d4["atr"][i4]
        if c <= 0 or atr_1d <= 0 or atr_4h <= 0:
            continue
        hi_d = max(d1["h"][id1 - lookback_1d + 1 : id1 + 1])
        lo_d = min(d1["l"][id1 - lookback_1d + 1 : id1 + 1])
        sl_pct = min(0.10, max(0.03, (sl_atr_mult * atr_1d) / c))
        if btc_bull and c > hi_d and d4["e20"][i4] > d4["e50"][i4]:
            out.append({"symbol": sym, "side": "LONG", "sl_dist_pct": sl_pct, "atr_4h": atr_1d * 0.5, "score": d4["ret14"][i4]})
        elif btc_bear and c < lo_d and d4["e20"][i4] < d4["e50"][i4]:
            out.append({"symbol": sym, "side": "SHORT", "sl_dist_pct": sl_pct, "atr_4h": atr_1d * 0.5, "score": -d4["ret14"][i4]})
    out.sort(key=lambda x: x["score"], reverse=True)
    return out


def main():
    t0 = time.time()
    data_1h, idx_1h, idx_4h, _, idx_1d = b5.load_or_download()
    sim_ts = idx_1h["BTCUSDT"][0][200:]
    f4, f1d = precompute_rich(idx_4h, idx_1d)

    print("=== IN-SAMPLE SENSITIVITY CHECK (2021-11 -> 2024-06) | $5,000 Fixed ===")
    # Trail sensitivity on T1 ($50/trade = 1% risk, max 3 slots -> max 3% total)
    for tr in (3.0, 3.5, 4.0):
        run_strategy(
            data_1h, sim_ts, f4, f1d, b5.SYMBOLS,
            f"T1 Trail={tr} ATR | 1%=$50/tr | 3 slots",
            lambda ts, a, b, s: sig_trend_v2(ts, a, b, s, 20, 0, 0, False, False, True, 1.0, 2.5),
            max_slots=3, risk_usd=50.0, tp1_r=None, trail_atr_mult=tr, breakeven_at_r=None,
        )

    # RS30% + No Coin1D (T1 + RS30%)
    for tr in (3.0, 3.5):
        run_strategy(
            data_1h, sim_ts, f4, f1d, b5.SYMBOLS,
            f"T1+RS30% Trail={tr} ATR | 1%=$50/tr | 3 slots",
            lambda ts, a, b, s: sig_trend_v2(ts, a, b, s, 20, 0, 0, False, False, True, 0.30, 2.5),
            max_slots=3, risk_usd=50.0, tp1_r=None, trail_atr_mult=tr, breakeven_at_r=None,
        )

    # 1D Donchian 10d & 14d
    for lb in (10, 14):
        run_strategy(
            data_1h, sim_ts, f4, f1d, b5.SYMBOLS,
            f"D1_{lb}d Donchian + Trail 3.5 | 1%=$50/tr",
            lambda ts, a, b, s, l=lb: sig_1d_donchian(ts, a, b, s, lookback_1d=l, sl_atr_mult=2.0),
            max_slots=3, risk_usd=50.0, tp1_r=None, trail_atr_mult=3.5, breakeven_at_r=None,
        )

    print(f"\nDone in {time.time()-t0:.1f}s.")


if __name__ == "__main__":
    main()
