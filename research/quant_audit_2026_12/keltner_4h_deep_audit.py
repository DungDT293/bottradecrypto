"""
Deep 5-Year Audit of Keltner 4H (m=2.5, atr_trail=4.5, tv=0.60, max_gross=1.25):
- Yearly, Quarterly, Monthly (61m) MTM PnL breakdown
- Per-coin breakdown across all 18 symbols
- Funding Rate Stress Test (+0.03%/day on open notional = 0.01% per 8h)
- Both Fixed $5,000 and Compounding from $5,000, IS vs OOS vs Full 5Y.
"""

import datetime
import math
import sys
import time
from collections import defaultdict
from pathlib import Path

import numpy as np

CUR_SCRATCH = Path(r"C:\Users\Admin\.gemini\antigravity\brain\b36a7952-7554-4de1-b206-08e4a3e6f1f3\scratch")
sys.path.insert(0, str(CUR_SCRATCH))

from subagent_intraday_breakout import (
    IS_START_TS,
    OOS_END_TS,
    SLIPPAGE,
    SPLIT_TS,
    START_CAPITAL,
    SYMBOLS_18,
    TAKER_FEE,
    make_keltner_strategy,
    prepare_data,
)


def run_detailed_keltner(
    master_ts, sym_data, symbols, ts_start, ts_end,
    tv=0.60, max_gross=1.25, compound=False, funding_per_8h=0.0, label="",
):
    strategy_fn = make_keltner_strategy(sym_data, "4h", 2.5, "atr_trail", 4.5, tv, 12.0, True)
    mask_indices = np.where((master_ts >= ts_start) & (master_ts < ts_end))[0].tolist()
    equity = START_CAPITAL
    peak_mtm = START_CAPITAL
    max_dd = 0.0
    max_dd_pct = 0.0

    positions = {}
    closed_trades = []  # (sym, pnl)
    hourly_mtm = []
    m_ts_list = master_ts.tolist()
    isnan = math.isnan

    for step_i, m_idx in enumerate(mask_indices):
        ts_int = m_ts_list[m_idx]
        sizing_eq = equity if compound else START_CAPITAL

        # Funding every 8 hours (00:00, 08:00, 16:00 UTC approx step_i % 8 == 0)
        if funding_per_8h > 0 and step_i % 8 == 0 and positions:
            for sym, pos in positions.items():
                o_px = sym_data[sym]["m_o1"][m_idx]
                if not isnan(o_px):
                    f_cost = (pos["qty"] * o_px) * funding_per_8h
                    equity -= f_cost
                    pos["entry_fee"] += f_cost

        desired = {}
        total_req_notional = 0.0
        for sym in symbols:
            o_px = sym_data[sym]["m_o1"][m_idx]
            if isnan(o_px):
                continue
            cur = positions.get(sym)
            des_side, req_not, new_state = strategy_fn(sym, m_idx, cur, sizing_eq)
            if des_side != 0 and req_not > 0.0:
                desired[sym] = (des_side, req_not, new_state)
                total_req_notional += req_not
            else:
                desired[sym] = (0, 0.0, new_state)

        cap_notional = sizing_eq * max_gross
        scale = (cap_notional / total_req_notional) if (total_req_notional > cap_notional and total_req_notional > 0.0) else 1.0

        for sym, (des_side, req_not, new_state) in desired.items():
            des_not = req_not * scale
            o_px = sym_data[sym]["m_o1"][m_idx]
            cur = positions.get(sym)

            if cur is not None:
                cur_side = cur["side"]
                if des_side != cur_side:
                    exit_px = o_px * (1.0 - SLIPPAGE) if cur_side == 1 else o_px * (1.0 + SLIPPAGE)
                    gross_pnl = cur["qty"] * (exit_px - cur["entry_px"]) * cur_side
                    exit_fee = (cur["qty"] * exit_px) * TAKER_FEE
                    net_delta = gross_pnl - exit_fee
                    equity += net_delta
                    closed_trades.append((sym, net_delta - cur["entry_fee"]))
                    del positions[sym]
                    cur = None
                elif new_state is not None:
                    cur["state"] = new_state

            if cur is None and des_side != 0 and des_not >= 10.0 and equity > 50.0:
                entry_px = o_px * (1.0 + SLIPPAGE) if des_side == 1 else o_px * (1.0 - SLIPPAGE)
                qty = des_not / entry_px
                entry_fee = des_not * TAKER_FEE
                equity -= entry_fee
                positions[sym] = {
                    "side": des_side,
                    "qty": qty,
                    "entry_px": entry_px,
                    "entry_fee": entry_fee,
                    "state": new_state if new_state is not None else {},
                }

        unrealized = 0.0
        for sym, pos in positions.items():
            c_px = sym_data[sym]["m_c1"][m_idx]
            if not isnan(c_px):
                unrealized += pos["qty"] * (c_px - pos["entry_px"]) * pos["side"]
        mtm = equity + unrealized
        if mtm > peak_mtm:
            peak_mtm = mtm
        dd = peak_mtm - mtm
        if dd > max_dd:
            max_dd = dd
            max_dd_pct = max(max_dd_pct, (dd / peak_mtm * 100.0) if peak_mtm > 0 else 0.0)
        hourly_mtm.append((ts_int, mtm))

    final_m_idx = mask_indices[-1]
    for sym, pos in list(positions.items()):
        c_px = sym_data[sym]["m_c1"][final_m_idx]
        if not isnan(c_px):
            exit_px = c_px * (1.0 - SLIPPAGE) if pos["side"] == 1 else c_px * (1.0 + SLIPPAGE)
            gross_pnl = pos["qty"] * (exit_px - pos["entry_px"]) * pos["side"]
            exit_fee = (pos["qty"] * exit_px) * TAKER_FEE
            net_delta = gross_pnl - exit_fee
            equity += net_delta
            closed_trades.append((sym, net_delta - pos["entry_fee"]))

    wins = [p for _, p in closed_trades if p > 0]
    losses = [p for _, p in closed_trades if p < 0]
    gw, gl = sum(wins), abs(sum(losses))
    pf = gw / gl if gl > 0 else 99.9
    wr = len(wins) / max(1, len(closed_trades)) * 100.0
    net = equity - START_CAPITAL
    daily_eq = np.array([x[1] for x in hourly_mtm[::24]], dtype=np.float64)
    d_ret = np.diff(daily_eq) / np.maximum(daily_eq[:-1], 1e-9)
    sh = (np.mean(d_ret) / np.std(d_ret, ddof=1) * math.sqrt(365.0)) if len(d_ret) > 2 and np.std(d_ret, ddof=1) > 0 else 0.0

    print(f"{label:<46} | N={len(closed_trades):>4} | WR={wr:>4.1f}% | PF={pf:>4.2f} | Net=${net:>+9.1f} ({net/START_CAPITAL*100:>+6.1f}%) | MaxDD=${max_dd:>7.1f} ({max_dd_pct:>4.1f}%) | Sh={sh:>4.2f}")
    return {"hourly_mtm": hourly_mtm, "closed_trades": closed_trades, "net": net}


def print_periodic(title, hourly_mtm):
    print(f"\n--- {title}: YEARLY / QUARTERLY / MONTHLY (MTM PnL $) ---")
    by_y, by_q, by_m = defaultdict(float), defaultdict(float), defaultdict(float)
    prev = START_CAPITAL
    for ts, eq in hourly_mtm[::24]:
        dt = datetime.datetime.fromtimestamp(ts / 1000, tz=datetime.timezone.utc)
        delta = eq - prev
        prev = eq
        by_y[str(dt.year)] += delta
        by_q[f"{dt.year}-Q{(dt.month - 1)//3 + 1}"] += delta
        by_m[dt.strftime("%Y-%m")] += delta

    print("Yearly: " + " | ".join(f"{y}: ${v:+.0f}" for y, v in sorted(by_y.items())))
    print("Quarterly:")
    q_items = [f"{q}:${v:+.0f}" for q, v in sorted(by_q.items())]
    for i in range(0, len(q_items), 5):
        print("  " + " | ".join(q_items[i : i + 5]))
    pos_m = sum(1 for v in by_m.values() if v > 0)
    print(f"Monthly ({pos_m}/{len(by_m)} green):")
    m_items = [f"{m}:${v:+.0f}" for m, v in sorted(by_m.items())]
    for i in range(0, len(m_items), 6):
        print("  " + " | ".join(m_items[i : i + 6]))


def main():
    t0 = time.time()
    master_ts, sym_data = prepare_data()

    print("=== 1. SUMMARY & FUNDING STRESS TEST (+0.03%/day = 0.01% per 8h) ===")
    r_fix = run_detailed_keltner(master_ts, sym_data, SYMBOLS_18, IS_START_TS, OOS_END_TS, 0.60, 1.25, False, 0.0, "5Y FIX  $5k (No Funding)")
    r_fix_f = run_detailed_keltner(master_ts, sym_data, SYMBOLS_18, IS_START_TS, OOS_END_TS, 0.60, 1.25, False, 0.0001, "5Y FIX  $5k (+Funding 0.03%/d)")
    r_cmp = run_detailed_keltner(master_ts, sym_data, SYMBOLS_18, IS_START_TS, OOS_END_TS, 0.60, 1.25, True, 0.0, "5Y COMP $5k (No Funding)")
    r_cmp_f = run_detailed_keltner(master_ts, sym_data, SYMBOLS_18, IS_START_TS, OOS_END_TS, 0.60, 1.25, True, 0.0001, "5Y COMP $5k (+Funding 0.03%/d)")
    run_detailed_keltner(master_ts, sym_data, SYMBOLS_18, IS_START_TS, SPLIT_TS, 0.60, 1.25, False, 0.0001, "IS FIX  $5k (+Funding 0.03%/d)")
    run_detailed_keltner(master_ts, sym_data, SYMBOLS_18, SPLIT_TS, OOS_END_TS, 0.60, 1.25, False, 0.0001, "OOS FIX $5k (+Funding 0.03%/d)")

    print_periodic("5Y FIX $5k (+Funding 0.03%/d)", r_fix_f["hourly_mtm"])
    print_periodic("5Y COMP $5k (+Funding 0.03%/d)", r_cmp_f["hourly_mtm"])

    print("\n=== 2. PER-COIN BREAKDOWN: 5Y FIX $5k (+Funding 0.03%/d) ===")
    by_sym = defaultdict(lambda: [0, 0, 0.0, 0.0, 0.0])  # N, W, pnl, gw, gl
    for sym, pnl in r_fix_f["closed_trades"]:
        by_sym[sym][0] += 1
        if pnl > 0:
            by_sym[sym][1] += 1
            by_sym[sym][3] += pnl
        else:
            by_sym[sym][4] += abs(pnl)
        by_sym[sym][2] += pnl
    pos_c = sum(1 for v in by_sym.values() if v[2] > 0)
    print(f"Positive coins: {pos_c}/{len(by_sym)}")
    for sym, (n, w, pnl, gw, gl) in sorted(by_sym.items(), key=lambda x: x[1][2], reverse=True):
        pf_c = gw / gl if gl > 0 else 99.9
        print(f"  {sym:<10}: N={n:>3} | WR={w/max(1,n)*100:>4.1f}% | PF={pf_c:>4.2f} | PnL=${pnl:>+8.2f}")

    print(f"\nDone in {time.time()-t0:.1f}s.")


if __name__ == "__main__":
    main()
