"""
Test why higher leverage / higher risk on $100 hits volatility drag or liquidation,
and check if any aggressive (MaxDD <= 75%, never liquidated) setup yields > 3%/mo over 5Y.
"""

import sys
import time
from pathlib import Path

sys.path.insert(0, r"C:\Users\Admin\.gemini\antigravity\brain\b36a7952-7554-4de1-b206-08e4a3e6f1f3\scratch")
sys.path.insert(0, r"d:\TOOL DUNG CODE\bottradecrypto\research\quant_audit_2026_12")

from subagent_intraday_breakout import IS_START_TS, OOS_END_TS, SPLIT_TS, prepare_data
from research_100usd_expanded import ALTS_17, LOW_MIN_ALTS, enrich_indicators, fmt, run_keltner_100, run_tsmom_100


def main():
    t0 = time.time()
    master_ts, sym_data = prepare_data()
    enrich_indicators(sym_data)

    print("=== AGGRESSIVE LEVERAGE TEST ON $100 (FULL 5Y: 2021-12 -> 2026-12) ===")
    for slots, tv, cap in [
        (8, 1.0, 4.0),
        (10, 1.2, 5.0),
        (12, 1.5, 6.0),
        (12, 2.0, 8.0),
        (15, 2.5, 10.0),
    ]:
        r = run_tsmom_100(master_ts, sym_data, LOW_MIN_ALTS, IS_START_TS, OOS_END_TS, (7, 14, 21, 30), slots, tv, cap, 5.0, True, 0.0001)
        print(fmt(f"TSMOM15 s={slots} tv={tv:.1f} cap={cap:.1f}x", r))

    for slots, rp, lev in [
        (2, 0.05, 3.0),
        (2, 0.07, 4.0),
        (2, 0.10, 5.0),
        (3, 0.06, 3.0),
        (4, 0.05, 2.5),
    ]:
        r = run_keltner_100(master_ts, sym_data, LOW_MIN_ALTS, IS_START_TS, OOS_END_TS, slots, 2.5, 4.5, rp, lev, 5.0, True, 0.0001)
        print(fmt(f"KC4H Low15 s={slots} r={rp*100:.0f}% lev={lev:.1f}x", r))

    print(f"\nDone in {time.time()-t0:.1f}s.")


if __name__ == "__main__":
    main()
