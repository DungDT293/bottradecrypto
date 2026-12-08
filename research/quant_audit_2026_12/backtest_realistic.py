"""
Realistic 5-Year Ablation & Lookahead Audit for Bosona / Quantum AI Hybrid Strategy.
Compares the original instant-fill backtest against realistic Limit-fill, penetration,
slippage/taker fees, Tier B SL->TP1, Mark-to-Market MaxDD, and lookahead/EMA200 fixes.
"""

import bisect
import sys
import time
from collections import defaultdict
from pathlib import Path

REPO_ROOT = Path(r"d:\TOOL DUNG CODE\bottradecrypto")
OLD_SCRATCH = Path(r"C:\Users\Admin\.gemini\antigravity\brain\892fef53-13ba-4f16-b79f-a9e279f40774\scratch")
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(OLD_SCRATCH))

import backtest_tp1_be_comparison as bt
import backtest_5y as b5
from config.config import load_config
from services.quantum_ai_engine import (
    QuantumAIEngine,
    apply_cross_sectional_breadth,
    apply_cross_sectional_rs_ranks,
)


def check_lookahead(idx_map, symbols, scan_ts):
    """Count how many times bisect_right(t_arr, ts) includes a candle whose close_time > ts."""
    leaks = {tf: 0 for tf in idx_map}
    for ts in scan_ts:
        for tf, idx_dict in idx_map.items():
            for sym in symbols:
                t_arr, k_arr = idx_dict[sym]
                i = bisect.bisect_right(t_arr, ts)
                if i > 0:
                    last_close = int(k_arr[i - 1][6])
                    if last_close > ts:
                        leaks[tf] += 1
    print("Lookahead check (candles with close_time > ts):", leaks)
    return sum(leaks.values())


def build_setups(data_1h, idx_1h, idx_4h, idx_2h, idx_1d, sim_ts, fix_1h_lookahead=False, fix_1d_ema200=False, hybrid_only=False):
    scan_ts = sim_ts[::4]
    cfg = load_config(str(REPO_ROOT / "config.yaml"))
    engine = QuantumAIEngine(cfg, None)

    # If fixing 1h lookahead, re-index 1h by close_time k[6]
    if fix_1h_lookahead:
        idx_1h_use = {sym: ([int(k[6]) for k in k_arr], k_arr) for sym, (_, k_arr) in idx_1h.items()}
    else:
        idx_1h_use = idx_1h

    d_window = 260 if fix_1d_ema200 else 60
    setups_by_bar = {}
    for ts in scan_ts:
        snapshots = []
        btc_trend_4h = None
        for sym in b5.SYMBOLS:
            t1_arr, k1_arr = idx_1h_use[sym]
            i1 = bisect.bisect_right(t1_arr, ts)
            if i1 < 60:
                continue
            t4_arr, k4_arr = idx_4h[sym]
            i4 = bisect.bisect_right(t4_arr, ts)
            if i4 < 60:
                continue
            t2_arr, k2_arr = idx_2h[sym]
            i2 = bisect.bisect_right(t2_arr, ts)
            t1d_arr, k1d_arr = idx_1d[sym]
            i1d = bisect.bisect_right(t1d_arr, ts)
            m = bt.build_snapshot(
                sym,
                k1_arr[max(0, i1 - 160):i1],
                k4_arr[max(0, i4 - 120):i4],
                k2_arr[max(0, i2 - 80):i2],
                k1d_arr[max(0, i1d - d_window):i1d],
                btc_trend_4h,
            )
            if m:
                if sym == "BTCUSDT":
                    btc_trend_4h = m.get("trend_4h")
                snapshots.append(m)
        if len(snapshots) < 10:
            continue
        apply_cross_sectional_breadth(snapshots)
        apply_cross_sectional_rs_ranks(snapshots)
        bar_setups = []
        for m in snapshots:
            if hybrid_only:
                s = engine.evaluate_hybrid_limit_pullback(m)
            else:
                s = (
                    engine.evaluate_hybrid_limit_pullback(m)
                    or engine.evaluate_quantum_85pct_confluence(m)
                    or engine.evaluate_admin_archetypes(m)
                )
            if s and s.get("has_setup"):
                bar_setups.append(s)
        if bar_setups:
            bar_setups.sort(key=lambda x: x.get("confidence", 0), reverse=True)
            setups_by_bar[ts] = bar_setups
    return setups_by_bar


def run_sim(
    setups_by_bar,
    data_1h,
    sim_ts,
    label,
    soft_be_r=0.45,
    time_stop_h=24,
    instant_fill=False,
    penetration_pct=0.0,
    ttl_h=10,
    pending_uses_slot=True,
    maker_fee=0.0004,
    taker_fee=0.0004,
    stop_slippage=0.0,
    tier_b_sl_to_tp1=False,
    mtm_dd=False,
):
    start_cap = 500.0
    equity = start_cap
    peak_eq = equity
    max_dd_usd = 0.0
    max_dd_pct_peak = 0.0
    risk_pct = 0.025

    open_pos = []
    pending = []
    closed = []
    filled_count = 0
    expired_count = 0

    for ts in sim_ts:
        # 1. Check pending limit orders (if not instant_fill)
        still_pending = []
        for pnd in pending:
            pnd["age_h"] += 1
            bar = data_1h[pnd["symbol"]].get(ts)
            if bar is None:
                if pnd["age_h"] < ttl_h:
                    still_pending.append(pnd)
                else:
                    expired_count += 1
                continue
            hi, lo, cl = float(bar[2]), float(bar[3]), float(bar[4])
            side, entry = pnd["side"], pnd["entry"]
            trig_px = entry * (1.0 - penetration_pct) if side == "LONG" else entry * (1.0 + penetration_pct)
            filled = (lo <= trig_px) if side == "LONG" else (hi >= trig_px)
            if filled:
                filled_count += 1
                entry_fee = pnd["notional_usd"] * maker_fee
                equity -= entry_fee
                pos = {
                    "symbol": pnd["symbol"], "side": side, "entry": entry,
                    "sl": pnd["sl"], "sl_dist": pnd["sl_dist"],
                    "tp1": pnd["tp1"], "tp2": pnd["tp2"], "tp3": pnd["tp3"],
                    "risk_usd": pnd["risk_usd"], "notional_usd": pnd["notional_usd"],
                    "rem_weight": 1.0, "tp1_hit": False, "tp2_hit": False,
                    "be_active": False, "age_h": 0, "realized_usd": -entry_fee,
                    "exit_reason": None, "close_ts": ts,
                }
                # Worst-case intrabar: if same bar also hits SL after fill, close at SL
                if (lo <= pos["sl"]) if side == "LONG" else (hi >= pos["sl"]):
                    sl_exec = pos["sl"] * (1.0 - stop_slippage) if side == "LONG" else pos["sl"] * (1.0 + stop_slippage)
                    pnl_r = ((sl_exec - entry) / pos["sl_dist"]) if side == "LONG" else ((entry - sl_exec) / pos["sl_dist"])
                    gross = pos["risk_usd"] * pnl_r
                    fees = pos["notional_usd"] * taker_fee
                    pos["realized_usd"] += (gross - fees)
                    equity += (gross - fees)
                    pos["exit_reason"] = "FULL_SL"
                    pos["close_ts"] = ts
                    closed.append(pos)
                else:
                    open_pos.append(pos)
            elif pnd["age_h"] < ttl_h:
                still_pending.append(pnd)
            else:
                expired_count += 1
        pending = still_pending

        # 2. Update open positions
        still_open = []
        for pos in open_pos:
            pos["age_h"] += 1
            bar = data_1h[pos["symbol"]].get(ts)
            if bar is None:
                still_open.append(pos)
                continue
            hi, lo, cl = float(bar[2]), float(bar[3]), float(bar[4])
            side, entry, sl, sl_dist = pos["side"], pos["entry"], pos["sl"], pos["sl_dist"]

            if (lo <= sl) if side == "LONG" else (hi >= sl):
                sl_exec = sl * (1.0 - stop_slippage) if side == "LONG" else sl * (1.0 + stop_slippage)
                pnl_r = ((sl_exec - entry) / sl_dist) if side == "LONG" else ((entry - sl_exec) / sl_dist)
                gross = pos["rem_weight"] * pos["risk_usd"] * pnl_r
                fees = pos["notional_usd"] * pos["rem_weight"] * taker_fee
                pos["realized_usd"] += (gross - fees)
                equity += (gross - fees)
                if pos["tp2_hit"]:
                    pos["exit_reason"] = "BE_AFTER_TP2"
                elif pos["tp1_hit"]:
                    pos["exit_reason"] = "BE_AFTER_TP1"
                elif pos["be_active"]:
                    pos["exit_reason"] = "SOFT_BE"
                else:
                    pos["exit_reason"] = "FULL_SL"
                pos["close_ts"] = ts
                closed.append(pos)
                continue

            if not pos["tp1_hit"] and ((hi >= pos["tp1"]) if side == "LONG" else (lo <= pos["tp1"])):
                w = 0.35
                gross = w * pos["risk_usd"] * 1.60
                fees = pos["notional_usd"] * w * maker_fee
                pos["realized_usd"] += (gross - fees)
                equity += (gross - fees)
                pos["rem_weight"] -= w
                pos["tp1_hit"] = True
                be_p = entry * (1.0015 if side == "LONG" else 0.9985)
                if (side == "LONG" and be_p > pos["sl"]) or (side == "SHORT" and be_p < pos["sl"]):
                    pos["sl"] = be_p
                    pos["be_active"] = True

            if pos["tp1_hit"] and not pos["tp2_hit"] and ((hi >= pos["tp2"]) if side == "LONG" else (lo <= pos["tp2"])):
                w = 0.35
                gross = w * pos["risk_usd"] * 2.80
                fees = pos["notional_usd"] * w * maker_fee
                pos["realized_usd"] += (gross - fees)
                equity += (gross - fees)
                pos["rem_weight"] -= w
                pos["tp2_hit"] = True
                if tier_b_sl_to_tp1:
                    if (side == "LONG" and pos["tp1"] > pos["sl"]) or (side == "SHORT" and pos["tp1"] < pos["sl"]):
                        pos["sl"] = pos["tp1"]

            if pos["tp2_hit"] and pos["rem_weight"] > 0 and ((hi >= pos["tp3"]) if side == "LONG" else (lo <= pos["tp3"])):
                w = pos["rem_weight"]
                gross = w * pos["risk_usd"] * 4.50
                fees = pos["notional_usd"] * w * maker_fee
                pos["realized_usd"] += (gross - fees)
                equity += (gross - fees)
                pos["rem_weight"] = 0.0
                pos["exit_reason"] = "TP3_FULL"
                pos["close_ts"] = ts
                closed.append(pos)
                continue

            if soft_be_r is not None and not pos["be_active"] and not pos["tp1_hit"]:
                fav_r = ((hi - entry) / sl_dist) if side == "LONG" else ((entry - lo) / sl_dist)
                if fav_r >= soft_be_r:
                    be_p = entry * (1.0015 if side == "LONG" else 0.9985)
                    if (side == "LONG" and be_p > pos["sl"]) or (side == "SHORT" and be_p < pos["sl"]):
                        pos["sl"] = be_p
                        pos["be_active"] = True

            if time_stop_h is not None and not pos["tp1_hit"] and pos["age_h"] >= time_stop_h:
                cl_exec = cl * (1.0 - stop_slippage) if side == "LONG" else cl * (1.0 + stop_slippage)
                pnl_r = ((cl_exec - entry) / sl_dist) if side == "LONG" else ((entry - cl_exec) / sl_dist)
                gross = pos["rem_weight"] * pos["risk_usd"] * pnl_r
                fees = pos["notional_usd"] * pos["rem_weight"] * taker_fee
                pos["realized_usd"] += (gross - fees)
                equity += (gross - fees)
                pos["exit_reason"] = "TIME_STOP_24H"
                pos["close_ts"] = ts
                closed.append(pos)
                continue

            still_open.append(pos)
        open_pos = still_open

        # 3. Track Drawdown (Closed vs Mark-to-Market)
        cur_eq = equity
        if mtm_dd:
            for pos in open_pos:
                bar = data_1h[pos["symbol"]].get(ts)
                if bar is not None:
                    cl = float(bar[4])
                    pnl_r = ((cl - pos["entry"]) / pos["sl_dist"]) if pos["side"] == "LONG" else ((pos["entry"] - cl) / pos["sl_dist"])
                    cur_eq += pos["rem_weight"] * pos["risk_usd"] * pnl_r

        if cur_eq >= peak_eq:
            peak_eq = cur_eq
        else:
            dd_usd = peak_eq - cur_eq
            dd_pct_peak = dd_usd / peak_eq * 100.0
            if dd_usd > max_dd_usd:
                max_dd_usd = dd_usd
            if dd_pct_peak > max_dd_pct_peak:
                max_dd_pct_peak = dd_pct_peak

        # 4. New setups
        used_slots = len(open_pos) + (len(pending) if pending_uses_slot else 0)
        if used_slots < 3 and ts in setups_by_bar:
            active_syms = {p["symbol"] for p in open_pos} | {p["symbol"] for p in pending}
            for s in setups_by_bar[ts]:
                if used_slots >= 3:
                    break
                if s["symbol"] in active_syms:
                    continue
                entry, sl = s["entry_price"], s["stop_loss"]
                sl_dist = abs(entry - sl)
                if sl_dist <= 0:
                    continue
                side = s["direction"]
                risk_usd = start_cap * risk_pct
                notional_usd = risk_usd / (sl_dist / entry)
                tp1 = entry + sl_dist * 1.60 if side == "LONG" else entry - sl_dist * 1.60
                tp2 = entry + sl_dist * 2.80 if side == "LONG" else entry - sl_dist * 2.80
                tp3 = entry + sl_dist * 4.50 if side == "LONG" else entry - sl_dist * 4.50

                if instant_fill:
                    entry_fee = notional_usd * maker_fee
                    equity -= entry_fee
                    open_pos.append({
                        "symbol": s["symbol"], "side": side, "entry": entry, "sl": sl, "sl_dist": sl_dist,
                        "tp1": tp1, "tp2": tp2, "tp3": tp3, "risk_usd": risk_usd, "notional_usd": notional_usd,
                        "rem_weight": 1.0, "tp1_hit": False, "tp2_hit": False, "be_active": False,
                        "age_h": 0, "realized_usd": -entry_fee, "exit_reason": None, "close_ts": ts,
                    })
                    filled_count += 1
                else:
                    pending.append({
                        "symbol": s["symbol"], "side": side, "entry": entry, "sl": sl, "sl_dist": sl_dist,
                        "tp1": tp1, "tp2": tp2, "tp3": tp3, "risk_usd": risk_usd, "notional_usd": notional_usd,
                        "age_h": 0,
                    })
                active_syms.add(s["symbol"])
                used_slots += 1

    wins = [t for t in closed if t["realized_usd"] > 0]
    losses = [t for t in closed if t["realized_usd"] < 0]
    gw = sum(t["realized_usd"] for t in wins)
    gl = abs(sum(t["realized_usd"] for t in losses))
    pf = gw / gl if gl > 0 else 99.9
    wr = len(wins) / max(1, len(closed)) * 100.0
    net = equity - start_cap
    dd_pct_orig = max_dd_usd / start_cap * 100.0
    sbe_n = sum(1 for t in closed if t["exit_reason"] == "SOFT_BE")
    print(
        f"{label:<46} | N={len(closed):>4} (Exp={expired_count:>4}) | WR={wr:>5.1f}% | PF={pf:>4.2f} | "
        f"Net={net:>+8.2f}$ | MaxDD=${max_dd_usd:>6.2f} ({dd_pct_orig:>5.1f}% of $500, {max_dd_pct_peak:>4.1f}% peak) | SoftBE={sbe_n}"
    )


def main():
    t0 = time.time()
    data_1h, idx_1h, idx_4h, idx_2h, idx_1d = b5.load_or_download()
    sim_ts = idx_1h["BTCUSDT"][0][200:]
    scan_ts = sim_ts[::4]

    print("=== 1. LOOKAHEAD AUDIT ===")
    check_lookahead({"1h": idx_1h, "2h": idx_2h, "4h": idx_4h, "1d": idx_1d}, b5.SYMBOLS, scan_ts)

    print("\nBuilding setups (original vs fixed 1H lookahead & 1D EMA200)...")
    setups_orig = build_setups(data_1h, idx_1h, idx_4h, idx_2h, idx_1d, sim_ts, fix_1h_lookahead=False, fix_1d_ema200=False)
    setups_fixed = build_setups(data_1h, idx_1h, idx_4h, idx_2h, idx_1d, sim_ts, fix_1h_lookahead=True, fix_1d_ema200=True)
    setups_hybrid = build_setups(data_1h, idx_1h, idx_4h, idx_2h, idx_1d, sim_ts, fix_1h_lookahead=True, fix_1d_ema200=True, hybrid_only=True)

    print("\n=== 2. ABLATION TABLE (5Y, Fixed $500 / $12.50 risk) ===")
    run_sim(setups_orig, data_1h, sim_ts, "0. Old Bug (InstantFill, 0.04%, ClosedDD)", instant_fill=True, pending_uses_slot=False)
    run_sim(setups_orig, data_1h, sim_ts, "1. Real Limit Touch + 10h TTL + PendingSlot", instant_fill=False, penetration_pct=0.0, pending_uses_slot=True)
    run_sim(setups_orig, data_1h, sim_ts, "2. Limit Penetrate 0.05% + 10h TTL + Slot", instant_fill=False, penetration_pct=0.0005, pending_uses_slot=True)
    run_sim(
        setups_fixed, data_1h, sim_ts,
        "3. Full Realistic (Fix1H/1D, Slip, TierB, MTM)",
        instant_fill=False, penetration_pct=0.0005, pending_uses_slot=True,
        maker_fee=0.0002, taker_fee=0.0005, stop_slippage=0.0005, tier_b_sl_to_tp1=True, mtm_dd=True,
    )
    run_sim(
        setups_hybrid, data_1h, sim_ts,
        "4. Full Realistic + Hybrid-Only",
        instant_fill=False, penetration_pct=0.0005, pending_uses_slot=True,
        maker_fee=0.0002, taker_fee=0.0005, stop_slippage=0.0005, tier_b_sl_to_tp1=True, mtm_dd=True,
    )
    run_sim(
        setups_fixed, data_1h, sim_ts,
        "5. Full Realistic Baseline (Strict BE, No TS)",
        soft_be_r=None, time_stop_h=None,
        instant_fill=False, penetration_pct=0.0005, pending_uses_slot=True,
        maker_fee=0.0002, taker_fee=0.0005, stop_slippage=0.0005, tier_b_sl_to_tp1=True, mtm_dd=True,
    )
    print(f"\nDone in {time.time()-t0:.1f}s.")


if __name__ == "__main__":
    main()
