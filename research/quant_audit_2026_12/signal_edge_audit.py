"""
Diagnostic Audit:
1. Simulator Sanity Check (Random signals vs Future-Oracle signals).
2. Pure Signal Edge (Forward return in R at +4h, +24h, +72h from next-bar open, no SL/TP),
   split by engine (Hybrid, Quantum85, AdminArchetypes) and IS (2021-11..2024-06) vs OOS (2024-07..2026-11).
3. Adverse Selection Check on Limit Orders (Filled vs Expired 10h TTL) + Market Entry test.
4. Confirm Tier A + Tier B impact in Row 3.
"""

import bisect
import datetime
import pickle
import random
import sys
import time
from collections import defaultdict
from pathlib import Path

REPO_ROOT = Path(r"d:\TOOL DUNG CODE\bottradecrypto")
OLD_SCRATCH = Path(r"C:\Users\Admin\.gemini\antigravity\brain\892fef53-13ba-4f16-b79f-a9e279f40774\scratch")
CUR_SCRATCH = Path(r"C:\Users\Admin\.gemini\antigravity\brain\b36a7952-7554-4de1-b206-08e4a3e6f1f3\scratch")
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(OLD_SCRATCH))
sys.path.insert(0, str(CUR_SCRATCH))

import backtest_tp1_be_comparison as bt
import backtest_5y as b5
from config.config import load_config
from services.quantum_ai_engine import (
    QuantumAIEngine,
    apply_cross_sectional_breadth,
    apply_cross_sectional_rs_ranks,
)

SETUPS_CACHE = CUR_SCRATCH / "cache_setups_fixed_5y.pkl"
IS_CUTOFF_MS = int(datetime.datetime(2024, 7, 1, tzinfo=datetime.timezone.utc).timestamp() * 1000)


def get_or_build_fixed_setups(idx_1h, idx_4h, idx_2h, idx_1d, sim_ts):
    if SETUPS_CACHE.exists():
        with open(SETUPS_CACHE, "rb") as f:
            return pickle.load(f)

    scan_ts = sim_ts[::4]
    cfg = load_config(str(REPO_ROOT / "config.yaml"))
    engine = QuantumAIEngine(cfg, None)
    idx_1h_closed = {sym: ([int(k[6]) for k in k_arr], k_arr) for sym, (_, k_arr) in idx_1h.items()}

    # Store per-engine setups separately so we can evaluate each cleanly
    setups_by_bar = {}
    for ts in scan_ts:
        snapshots = []
        btc_trend_4h = None
        for sym in b5.SYMBOLS:
            t1_arr, k1_arr = idx_1h_closed[sym]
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
                k1d_arr[max(0, i1d - 260):i1d],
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
            s_hyb = engine.evaluate_hybrid_limit_pullback(m)
            if s_hyb and s_hyb.get("has_setup"):
                s_hyb["_engine"] = "Hybrid"
                bar_setups.append(s_hyb)
                continue
            s_q85 = engine.evaluate_quantum_85pct_confluence(m)
            if s_q85 and s_q85.get("has_setup"):
                s_q85["_engine"] = "Quantum85"
                bar_setups.append(s_q85)
                continue
            s_adm = engine.evaluate_admin_archetypes(m)
            if s_adm and s_adm.get("has_setup"):
                s_adm["_engine"] = "AdminArch"
                bar_setups.append(s_adm)
        if bar_setups:
            bar_setups.sort(key=lambda x: x.get("confidence", 0), reverse=True)
            setups_by_bar[ts] = bar_setups

    with open(SETUPS_CACHE, "wb") as f:
        pickle.dump(setups_by_bar, f)
    return setups_by_bar


def sim_market_or_limit(
    setups_by_bar, data_1h, sim_ts, label,
    mode="limit", penetration=0.0005, soft_be_r=0.45, time_stop_h=24,
    tier_a=False, tier_b=True, taker_fee=0.0005, maker_fee=0.0002, slip=0.0005,
    ts_filter=None,
):
    start_cap = 500.0
    equity = start_cap
    peak_eq = equity
    max_dd_usd = 0.0
    open_pos, pending, closed = [], [], []
    risk_pct = 0.025

    for idx_bar, ts in enumerate(sim_ts):
        if ts_filter is not None and not ts_filter(ts):
            continue

        # Pending limit orders
        still_pending = []
        for pnd in pending:
            pnd["age_h"] += 1
            bar = data_1h[pnd["symbol"]].get(ts)
            if bar is None:
                if pnd["age_h"] < 10:
                    still_pending.append(pnd)
                continue
            hi, lo = float(bar[2]), float(bar[3])
            side, entry = pnd["side"], pnd["entry"]
            trig = entry * (1.0 - penetration) if side == "LONG" else entry * (1.0 + penetration)
            if (lo <= trig) if side == "LONG" else (hi >= trig):
                fee = pnd["notional_usd"] * maker_fee
                equity -= fee
                pos = {**pnd, "rem_weight": 1.0, "tp1_hit": False, "tp2_hit": False, "be_active": False, "age_h": 0, "realized_usd": -fee}
                if (lo <= pos["sl"]) if side == "LONG" else (hi >= pos["sl"]):
                    sl_ex = pos["sl"] * (1.0 - slip) if side == "LONG" else pos["sl"] * (1.0 + slip)
                    pnl_r = ((sl_ex - entry) / pos["sl_dist"]) if side == "LONG" else ((entry - sl_ex) / pos["sl_dist"])
                    g = pos["risk_usd"] * pnl_r - pos["notional_usd"] * taker_fee
                    pos["realized_usd"] += g
                    equity += g
                    closed.append(pos)
                else:
                    open_pos.append(pos)
            elif pnd["age_h"] < 10:
                still_pending.append(pnd)
        pending = still_pending

        # Open positions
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
                sl_ex = sl * (1.0 - slip) if side == "LONG" else sl * (1.0 + slip)
                pnl_r = ((sl_ex - entry) / sl_dist) if side == "LONG" else ((entry - sl_ex) / sl_dist)
                g = pos["rem_weight"] * pos["risk_usd"] * pnl_r - pos["notional_usd"] * pos["rem_weight"] * taker_fee
                pos["realized_usd"] += g
                equity += g
                closed.append(pos)
                continue

            if not pos["tp1_hit"] and ((hi >= pos["tp1"]) if side == "LONG" else (lo <= pos["tp1"])):
                w = 0.35
                g = w * pos["risk_usd"] * 1.60 - pos["notional_usd"] * w * maker_fee
                pos["realized_usd"] += g
                equity += g
                pos["rem_weight"] -= w
                pos["tp1_hit"] = True
                be_p = entry * (1.0015 if side == "LONG" else 0.9985)
                if (side == "LONG" and be_p > pos["sl"]) or (side == "SHORT" and be_p < pos["sl"]):
                    pos["sl"] = be_p
                    pos["be_active"] = True

            if pos["tp1_hit"] and not pos["tp2_hit"] and ((hi >= pos["tp2"]) if side == "LONG" else (lo <= pos["tp2"])):
                w = 0.35
                g = w * pos["risk_usd"] * 2.80 - pos["notional_usd"] * w * maker_fee
                pos["realized_usd"] += g
                equity += g
                pos["rem_weight"] -= w
                pos["tp2_hit"] = True
                if tier_b:
                    if (side == "LONG" and pos["tp1"] > pos["sl"]) or (side == "SHORT" and pos["tp1"] < pos["sl"]):
                        pos["sl"] = pos["tp1"]

            if pos["tp2_hit"] and pos["rem_weight"] > 0 and ((hi >= pos["tp3"]) if side == "LONG" else (lo <= pos["tp3"])):
                w = pos["rem_weight"]
                g = w * pos["risk_usd"] * 4.50 - pos["notional_usd"] * w * maker_fee
                pos["realized_usd"] += g
                equity += g
                closed.append(pos)
                continue

            if soft_be_r is not None and not pos["be_active"] and not pos["tp1_hit"]:
                fav_r = ((hi - entry) / sl_dist) if side == "LONG" else ((entry - lo) / sl_dist)
                if fav_r >= soft_be_r:
                    be_p = entry * (1.0015 if side == "LONG" else 0.9985)
                    if (side == "LONG" and be_p > pos["sl"]) or (side == "SHORT" and be_p < pos["sl"]):
                        pos["sl"] = be_p
                        pos["be_active"] = True

            # Tier A (live: unlocked when tp1_hit or be_active)
            if tier_a and (pos["tp1_hit"] or pos["be_active"]):
                fav_pct = ((hi - entry) / entry * 100.0) if side == "LONG" else ((entry - lo) / entry * 100.0)
                lock_pct = None
                for thresh, lk in ((10.0, 6.0), (6.0, 3.2), (3.0, 2.2), (2.0, 1.4), (1.2, 0.8)):
                    if fav_pct >= thresh:
                        lock_pct = lk
                        break
                if lock_pct is not None:
                    t_sl = entry * (1.0 + lock_pct / 100.0) if side == "LONG" else entry * (1.0 - lock_pct / 100.0)
                    if (side == "LONG" and t_sl > pos["sl"]) or (side == "SHORT" and t_sl < pos["sl"]):
                        pos["sl"] = t_sl

            if time_stop_h is not None and not pos["tp1_hit"] and pos["age_h"] >= time_stop_h:
                cl_ex = cl * (1.0 - slip) if side == "LONG" else cl * (1.0 + slip)
                pnl_r = ((cl_ex - entry) / sl_dist) if side == "LONG" else ((entry - cl_ex) / sl_dist)
                g = pos["rem_weight"] * pos["risk_usd"] * pnl_r - pos["notional_usd"] * pos["rem_weight"] * taker_fee
                pos["realized_usd"] += g
                equity += g
                closed.append(pos)
                continue

            still_open.append(pos)
        open_pos = still_open

        if equity >= peak_eq:
            peak_eq = equity
        else:
            max_dd_usd = max(max_dd_usd, peak_eq - equity)

        used = len(open_pos) + len(pending)
        if used < 3 and ts in setups_by_bar:
            active_syms = {p["symbol"] for p in open_pos} | {p["symbol"] for p in pending}
            for s in setups_by_bar[ts]:
                if used >= 3:
                    break
                if s["symbol"] in active_syms:
                    continue
                side = s["direction"]
                sl = s["stop_loss"]
                if mode == "market":
                    bar = data_1h[s["symbol"]].get(ts)
                    if bar is None:
                        continue
                    raw_open = float(bar[1])
                    entry = raw_open * (1.0 + slip) if side == "LONG" else raw_open * (1.0 - slip)
                    sl_dist = abs(entry - sl)
                    if sl_dist <= 0 or (side == "LONG" and sl >= entry) or (side == "SHORT" and sl <= entry):
                        continue
                    risk_usd = start_cap * risk_pct
                    notional_usd = risk_usd / (sl_dist / entry)
                    fee = notional_usd * taker_fee
                    equity -= fee
                    open_pos.append({
                        "symbol": s["symbol"], "side": side, "entry": entry, "sl": sl, "sl_dist": sl_dist,
                        "tp1": entry + sl_dist * 1.60 if side == "LONG" else entry - sl_dist * 1.60,
                        "tp2": entry + sl_dist * 2.80 if side == "LONG" else entry - sl_dist * 2.80,
                        "tp3": entry + sl_dist * 4.50 if side == "LONG" else entry - sl_dist * 4.50,
                        "risk_usd": risk_usd, "notional_usd": notional_usd,
                        "rem_weight": 1.0, "tp1_hit": False, "tp2_hit": False, "be_active": False,
                        "age_h": 0, "realized_usd": -fee,
                    })
                else:
                    entry = s["entry_price"]
                    sl_dist = abs(entry - sl)
                    if sl_dist <= 0:
                        continue
                    risk_usd = start_cap * risk_pct
                    notional_usd = risk_usd / (sl_dist / entry)
                    pending.append({
                        "symbol": s["symbol"], "side": side, "entry": entry, "sl": sl, "sl_dist": sl_dist,
                        "tp1": entry + sl_dist * 1.60 if side == "LONG" else entry - sl_dist * 1.60,
                        "tp2": entry + sl_dist * 2.80 if side == "LONG" else entry - sl_dist * 2.80,
                        "tp3": entry + sl_dist * 4.50 if side == "LONG" else entry - sl_dist * 4.50,
                        "risk_usd": risk_usd, "notional_usd": notional_usd, "age_h": 0,
                    })
                active_syms.add(s["symbol"])
                used += 1

    wins = [t for t in closed if t["realized_usd"] > 0]
    losses = [t for t in closed if t["realized_usd"] < 0]
    gw = sum(t["realized_usd"] for t in wins)
    gl = abs(sum(t["realized_usd"] for t in losses))
    pf = gw / gl if gl > 0 else 99.9
    wr = len(wins) / max(1, len(closed)) * 100.0
    print(f"{label:<48} | N={len(closed):>4} | WR={wr:>5.1f}% | PF={pf:>4.2f} | Net={equity-start_cap:>+8.2f}$ | MaxDD=${max_dd_usd:>6.2f}")


def measure_pure_edge_and_adverse_selection(setups_by_bar, data_1h, sim_ts):
    ts_to_idx = {ts: i for i, ts in enumerate(sim_ts)}
    by_eng = defaultdict(lambda: {"4h": [], "24h": [], "72h": []})
    filled_fwd = {"4h": [], "24h": [], "72h": []}
    expired_fwd = {"4h": [], "24h": [], "72h": []}

    for ts, setups in setups_by_bar.items():
        if ts not in ts_to_idx:
            continue
        i0 = ts_to_idx[ts]
        if i0 + 73 >= len(sim_ts):
            continue
        for s in setups:
            sym = s["symbol"]
            side = s["direction"]
            b0 = data_1h[sym].get(sim_ts[i0])
            if b0 is None:
                continue
            mkt_entry = float(b0[1])  # next bar open after closed signal
            sl_dist = abs(s["entry_price"] - s["stop_loss"])
            if sl_dist <= 0:
                continue

            # Forward R at 4h, 24h, 72h from market open
            r_vals = {}
            for h_lbl, off in (("4h", 4), ("24h", 24), ("72h", 72)):
                bh = data_1h[sym].get(sim_ts[i0 + off])
                if bh is not None:
                    px = float(bh[4])
                    r = ((px - mkt_entry) / sl_dist) if side == "LONG" else ((mkt_entry - px) / sl_dist)
                    r_vals[h_lbl] = r
                    by_eng[s["_engine"]][h_lbl].append(r)
                    by_eng["ALL"][h_lbl].append(r)

            # Check if Limit order would fill within 10h
            lim_px = s["entry_price"]
            trig = lim_px * 0.9995 if side == "LONG" else lim_px * 1.0005
            did_fill = False
            for k in range(1, 11):
                bk = data_1h[sym].get(sim_ts[i0 + k])
                if bk is None:
                    continue
                hi, lo = float(bk[2]), float(bk[3])
                if (lo <= trig) if side == "LONG" else (hi >= trig):
                    did_fill = True
                    break
            target = filled_fwd if did_fill else expired_fwd
            for h_lbl, r in r_vals.items():
                target[h_lbl].append(r)

    print("\n=== STEP 2: PURE ENTRY SIGNAL EDGE (Forward R from Market Open, NO SL/TP) ===")
    for eng in ("ALL", "Hybrid", "Quantum85", "AdminArch"):
        d = by_eng[eng]
        n = len(d["24h"])
        if n == 0:
            continue
        m4 = sum(d["4h"]) / len(d["4h"])
        m24 = sum(d["24h"]) / len(d["24h"])
        m72 = sum(d["72h"]) / len(d["72h"])
        print(f"  {eng:<12}: N={n:>5} | Avg +4h={m4:>+.4f}R | Avg +24h={m24:>+.4f}R | Avg +72h={m72:>+.4f}R")

    print("\n=== STEP 3: ADVERSE SELECTION (Filled Limit vs Expired 10h TTL) ===")
    for lbl, d in (("Limit FILLED (<=10h)", filled_fwd), ("Limit EXPIRED (>10h)", expired_fwd)):
        n = len(d["24h"])
        m4 = sum(d["4h"]) / len(d["4h"])
        m24 = sum(d["24h"]) / len(d["24h"])
        m72 = sum(d["72h"]) / len(d["72h"])
        print(f"  {lbl:<22}: N={n:>5} | Avg +4h={m4:>+.4f}R | Avg +24h={m24:>+.4f}R | Avg +72h={m72:>+.4f}R")


def main():
    t0 = time.time()
    data_1h, idx_1h, idx_4h, idx_2h, idx_1d = b5.load_or_download()
    sim_ts = idx_1h["BTCUSDT"][0][200:]

    print("Loading/Building fixed setups (no 1H lookahead, 1D EMA200=260)...", flush=True)
    setups_fixed = get_or_build_fixed_setups(idx_1h, idx_4h, idx_2h, idx_1d, sim_ts)

    print("\n=== STEP 1: SIMULATOR SANITY CHECK ===", flush=True)
    rng = random.Random(42)
    rand_setups = {}
    for ts in sim_ts[::4]:
        sym = rng.choice([s for s in b5.SYMBOLS if s != "BTCUSDT"])
        b = data_1h[sym].get(ts)
        if b:
            px = float(b[1])
            side = rng.choice(["LONG", "SHORT"])
            sl = px * (0.96 if side == "LONG" else 1.04)
            rand_setups[ts] = [{"symbol": sym, "direction": side, "entry_price": px, "stop_loss": sl, "confidence": 80}]
    sim_market_or_limit(rand_setups, data_1h, sim_ts, "Sanity 1: Random Market Signals", mode="market")

    oracle_setups = {}
    ts_to_idx = {ts: i for i, ts in enumerate(sim_ts)}
    for ts in sim_ts[::8]:
        i0 = ts_to_idx[ts]
        if i0 + 12 >= len(sim_ts):
            continue
        sym = "ETHUSDT"
        b0, b12 = data_1h[sym].get(ts), data_1h[sym].get(sim_ts[i0 + 12])
        if b0 and b12:
            px0, px12 = float(b0[1]), float(b12[4])
            side = "LONG" if px12 > px0 else "SHORT"
            sl = px0 * (0.96 if side == "LONG" else 1.04)
            oracle_setups[ts] = [{"symbol": sym, "direction": side, "entry_price": px0, "stop_loss": sl, "confidence": 99}]
    sim_market_or_limit(oracle_setups, data_1h, sim_ts, "Sanity 2: Oracle (12h Future Peek)", mode="market")

    measure_pure_edge_and_adverse_selection(setups_fixed, data_1h, sim_ts)

    print("\n=== STEP 4: TIER A+B CHECK & MARKET ENTRY TEST ===", flush=True)
    sim_market_or_limit(setups_fixed, data_1h, sim_ts, "Limit + Tier B only (Row 3 ref)", mode="limit", tier_a=False, tier_b=True)
    sim_market_or_limit(setups_fixed, data_1h, sim_ts, "Limit + Tier A + Tier B (Full Live)", mode="limit", tier_a=True, tier_b=True)
    sim_market_or_limit(setups_fixed, data_1h, sim_ts, "Market Entry + SoftBE 0.45R + TS24h", mode="market", tier_a=True, tier_b=True)
    hyb_only = {ts: [s for s in lst if s["_engine"] == "Hybrid"] for ts, lst in setups_fixed.items()}
    hyb_only = {ts: lst for ts, lst in hyb_only.items() if lst}
    sim_market_or_limit(hyb_only, data_1h, sim_ts, "Market Entry (Hybrid Only) + SoftBE+TS", mode="market", tier_a=True, tier_b=True)
    print(f"\nDone in {time.time()-t0:.1f}s.", flush=True)


if __name__ == "__main__":
    main()
