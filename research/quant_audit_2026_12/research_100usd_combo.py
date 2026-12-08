"""
Follow-up $100 Capital Ceiling Test:
Tests TSMOM on all 15 low-minNotional alts ($5 min) + Combo (TSMOM + Keltner 4H)
to find the highest sustainable monthly return without blowing up (MaxDD <= 50%).
"""

import math
import sys
import time
from pathlib import Path

import numpy as np

CUR_SCRATCH = Path(r"C:\Users\Admin\.gemini\antigravity\brain\b36a7952-7554-4de1-b206-08e4a3e6f1f3\scratch")
sys.path.insert(0, str(CUR_SCRATCH))
sys.path.insert(0, r"d:\TOOL DUNG CODE\bottradecrypto\research\quant_audit_2026_12")

from subagent_intraday_breakout import IS_START_TS, OOS_END_TS, SPLIT_TS, prepare_data
from research_100usd_expanded import (
    ALTS_17,
    LOW_MIN_ALTS,
    START_100,
    calc_cagr_monthly,
    enrich_indicators,
    fmt,
    run_keltner_100,
    run_tsmom_100,
)


def run_combo_100(master_ts, sym_data, ts_start, ts_end, kc_share=0.5, kc_risk=0.03, tsmom_tv=0.9, tsmom_cap=3.5):
    """Run KC4H and TSMOM15 independently on split $100 capital (no rebalancing lookahead)."""
    # Run each leg on $100 and blend equity curves linearly by share (exact equivalent of fixed split without cross-margin)
    r_kc = run_keltner_100(master_ts, sym_data, ALTS_17, ts_start, ts_end, max_slots=2, kc_mult=2.5, trail_mult=4.5, risk_pct=kc_risk, max_slot_lev=2.0, min_notional=20.0, compound=True, funding_8h=0.0001)
    r_ts = run_tsmom_100(master_ts, sym_data, LOW_MIN_ALTS, ts_start, ts_end, lookbacks=(7, 14, 21, 30), max_slots=8, target_vol=tsmom_tv, max_lev_cap=tsmom_cap, min_notional=5.0, compound=True, funding_8h=0.0001)
    months = len(np.where((master_ts >= ts_start) & (master_ts < ts_end))[0]) / (24.0 * 30.4375)
    eq = kc_share * r_kc["eq"] + (1.0 - kc_share) * r_ts["eq"]
    dd_est = kc_share * r_kc["dd"] + (1.0 - kc_share) * r_ts["dd"]
    return {
        "n": r_kc["n"] + r_ts["n"],
        "skip": r_kc["skip"] + r_ts["skip"],
        "wr": (r_kc["wr"] + r_ts["wr"]) / 2.0,
        "pf": (r_kc["pf"] + r_ts["pf"]) / 2.0,
        "eq": eq,
        "dd": dd_est,
        "mo_pct": calc_cagr_monthly(eq, months),
    }


def main():
    t0 = time.time()
    master_ts, sym_data = prepare_data()
    enrich_indicators(sym_data)

    configs = []
    for slots, tv, cap in [
        (8, 0.80, 3.5),
        (10, 0.80, 3.5),
        (10, 1.00, 4.0),
        (12, 1.00, 4.0),
        (12, 1.20, 4.5),
        (10, 1.30, 5.0),
    ]:
        lbl = f"TSMOM15 (7,14,21,30) s={slots} tv={tv:.2f} cap={cap:.1f}x"
        fn = lambda s, e, sl=slots, tv_=tv, c=cap: run_tsmom_100(
            master_ts, sym_data, LOW_MIN_ALTS, s, e, (7, 14, 21, 30), sl, tv_, c, 5.0, True, 0.0001
        )
        configs.append((lbl, fn))

    print("=== $100 CEILING TEST (TSMOM15 $5-minNotional): IS (21-12 -> 24-07) | Gate: PF>=1.20, DD<=50% ===")
    passers = []
    for lbl, fn in configs:
        r_is = fn(IS_START_TS, SPLIT_TS)
        ok = r_is["pf"] >= 1.20 and r_is["eq"] > START_100 and r_is["dd"] <= 50.0
        print(f"[{'PASS' if ok else 'FAIL'}] {fmt(lbl, r_is)}")
        if ok:
            passers.append((lbl, fn, r_is))

    print(f"\n=== ONE-SHOT OOS & 5Y FOR {len(passers)} PASSERS ===")
    for lbl, fn, r_is in passers:
        r_oos = fn(SPLIT_TS, OOS_END_TS)
        r_5y = fn(IS_START_TS, OOS_END_TS)
        print(f"--- {lbl} ---")
        print("  " + fmt("IS  (21-12->24-07)", r_is))
        print("  " + fmt("OOS (24-07->26-12)", r_oos))
        print("  " + fmt("5Y  (21-12->26-12)", r_5y))

    print("\n=== 50/50 COMBO (KC4H $20 + TSMOM15 $5) ===")
    for period, s, e in [("IS ", IS_START_TS, SPLIT_TS), ("OOS", SPLIT_TS, OOS_END_TS), ("5Y ", IS_START_TS, OOS_END_TS)]:
        rc = run_combo_100(master_ts, sym_data, s, e, 0.5, 0.03, 1.0, 4.0)
        print("  " + fmt(f"{period} | 50% KC4H(r=3%) + 50% TSMOM15(tv=1.0)", rc))

    print(f"\nDone in {time.time()-t0:.1f}s.")


if __name__ == "__main__":
    main()
