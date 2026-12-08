"""
ONE-SHOT Out-of-Sample (2024-07 -> 2026-12) Verification for the 2 locked In-Sample winners:
  1. T1: 4H Donchian 20 + BTC 4H Trend + Market Entry + Trail 3.5 ATR (1% = $50/trade, 3 slots)
  2. D1_14d: 14-Day Daily Donchian + BTC 4H Trend + Market Entry + Trail 3.5*0.5*ATR1D (1% = $50/trade, 3 slots)
Also prints Full 5-Year (2021-11 -> 2026-12) stats on $5,000 Fixed & Compounding.
"""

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
from research_t1_in_sample import sig_1d_donchian


def main():
    t0 = time.time()
    data_1h, idx_1h, idx_4h, _, idx_1d = b5.load_or_download()
    sim_ts = idx_1h["BTCUSDT"][0][200:]
    max_ts = sim_ts[-1] + 1
    f4, f1d = precompute_rich(idx_4h, idx_1d)

    print("=== OUT-OF-SAMPLE TEST (2024-07 -> 2026-12) | $5,000 Fixed ($50/trade = 1%) ===")
    run_strategy(
        data_1h, sim_ts, f4, f1d, b5.SYMBOLS,
        "OOS: T1 (4H Donch20 + Trail 3.5 ATR)",
        lambda ts, a, b, s: sig_trend_v2(ts, a, b, s, 20, 0, 0, False, False, True, 1.0, 2.5),
        max_slots=3, risk_usd=50.0, tp1_r=None, trail_atr_mult=3.5, breakeven_at_r=None,
        start_ms=IS_END_MS, end_ms=max_ts,
    )
    run_strategy(
        data_1h, sim_ts, f4, f1d, b5.SYMBOLS,
        "OOS: D1_14d (14d Donchian + Trail)",
        lambda ts, a, b, s: sig_1d_donchian(ts, a, b, s, lookback_1d=14, sl_atr_mult=2.0),
        max_slots=3, risk_usd=50.0, tp1_r=None, trail_atr_mult=3.5, breakeven_at_r=None,
        start_ms=IS_END_MS, end_ms=max_ts,
    )

    print("\n=== FULL 5-YEAR COMBINED (2021-11 -> 2026-12) | $5,000 Fixed ($50/trade = 1%) ===")
    run_strategy(
        data_1h, sim_ts, f4, f1d, b5.SYMBOLS,
        "5Y: T1 (4H Donch20 + Trail 3.5 ATR) [1%=$50]",
        lambda ts, a, b, s: sig_trend_v2(ts, a, b, s, 20, 0, 0, False, False, True, 1.0, 2.5),
        max_slots=3, risk_usd=50.0, tp1_r=None, trail_atr_mult=3.5, breakeven_at_r=None,
        start_ms=0, end_ms=max_ts,
    )
    run_strategy(
        data_1h, sim_ts, f4, f1d, b5.SYMBOLS,
        "5Y: D1_14d (14d Donchian + Trail) [1%=$50]",
        lambda ts, a, b, s: sig_1d_donchian(ts, a, b, s, lookback_1d=14, sl_atr_mult=2.0),
        max_slots=3, risk_usd=50.0, tp1_r=None, trail_atr_mult=3.5, breakeven_at_r=None,
        start_ms=0, end_ms=max_ts,
    )
    print(f"\nDone in {time.time()-t0:.1f}s.")


if __name__ == "__main__":
    main()
