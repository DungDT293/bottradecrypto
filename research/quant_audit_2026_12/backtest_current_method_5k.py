"""
Realistic 5-Year Backtest of the EXACT Current Live Methodology (v2.9.8) on $5,000 Capital:
- Engines: Hybrid EMA Limit Pullback (10h TTL) + Donchian20 4H Breakout (12h TTL, max 2 slots)
- Exit: 35/35/30 + SoftBE 0.45R + Tier A (early profit lock) + Tier B (SL->TP1 on TP2) + Time-Stop 24h
- Realistic Execution: Zero 1H lookahead, 1D EMA200=260, Limit penetrate 0.05%, Pending uses slot,
  Maker 0.02% / Taker 0.05% + 0.05% slippage on SL/SoftBE/TimeStop, Mark-to-Market MaxDD.
"""

import bisect
import pickle
import sys
import time
from pathlib import Path

REPO_ROOT = Path(r"d:\TOOL DUNG CODE\bottradecrypto")
OLD_SCRATCH = Path(r"C:\Users\Admin\.gemini\antigravity\brain\892fef53-13ba-4f16-b79f-a9e279f40774\scratch")
CUR_SCRATCH = Path(r"C:\Users\Admin\.gemini\antigravity\brain\b36a7952-7554-4de1-b206-08e4a3e6f1f3\scratch")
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

SETUPS_CACHE = CUR_SCRATCH / "cache_setups_live_method_5y.pkl"


def get_or_build_live_setups(idx_1h, idx_4h, idx_2h, idx_1d, sim_ts):
    if SETUPS_CACHE.exists():
        with open(SETUPS_CACHE, "rb") as f:
            return pickle.load(f)

    scan_ts = sim_ts[::4]
    cfg = load_config(str(REPO_ROOT / "config.yaml"))
    engine = QuantumAIEngine(cfg, None)
    idx_1h_closed = {sym: ([int(k[6]) for k in k_arr], k_arr) for sym, (_, k_arr) in idx_1h.items()}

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
                s_hyb["_eng"] = "HYBRID"
                bar_setups.append(s_hyb)
            s_don = engine.evaluate_donchian20_4h_breakout(m)
            if s_don and s_don.get("has_setup"):
                s_don["_eng"] = "DONCHIAN"
                bar_setups.append(s_don)
        if bar_setups:
            bar_setups.sort(key=lambda x: x.get("confidence", 0), reverse=True)
            setups_by_bar[ts] = bar_setups

    with open(SETUPS_CACHE, "wb") as f:
        pickle.dump(setups_by_bar, f)
    return setups_by_bar


def run_5k(
    setups_by_bar, data_1h, sim_ts, label,
    allowed_engines=("HYBRID", "DONCHIAN"),
    start_cap=5000.0, risk_pct=0.025, compound=False,
    penetration=0.0005, maker_fee=0.0002, taker_fee=0.0005, slip=0.0005,
):
    equity = start_cap
    peak_eq = equity
    max_dd_usd = 0.0
    max_dd_pct = 0.0
    open_pos, pending, closed = [], [], []
    expired = 0

    for ts in sim_ts:
        # 1. Pending limit orders
        still_pending = []
        for pnd in pending:
            pnd["age_h"] += 1
            ttl = 12 if pnd["eng"] == "DONCHIAN" else 10
            bar = data_1h[pnd["symbol"]].get(ts)
            if bar is None:
                if pnd["age_h"] < ttl:
                    still_pending.append(pnd)
                else:
                    expired += 1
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
                    pos["exit_reason"] = "FULL_SL"
                    closed.append(pos)
                else:
                    open_pos.append(pos)
            elif pnd["age_h"] < ttl:
                still_pending.append(pnd)
            else:
                expired += 1
        pending = still_pending

        # 2. Open positions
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
                pos["exit_reason"] = "BE/TRAIL" if pos["be_active"] else "FULL_SL"
                closed.append(pos)
                continue

            if not pos["tp1_hit"] and ((hi >= pos["tp1"]) if side == "LONG" else (lo <= pos["tp1"])):
                w = 0.40 if pos["eng"] == "DONCHIAN" else 0.35
                tp1_r = 1.80 if pos["eng"] == "DONCHIAN" else 1.60
                g = w * pos["risk_usd"] * tp1_r - pos["notional_usd"] * w * maker_fee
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
                if pos["eng"] != "DONCHIAN":
                    if (side == "LONG" and pos["tp1"] > pos["sl"]) or (side == "SHORT" and pos["tp1"] < pos["sl"]):
                        pos["sl"] = pos["tp1"]

            if pos["tp2_hit"] and pos["rem_weight"] > 0 and ((hi >= pos["tp3"]) if side == "LONG" else (lo <= pos["tp3"])):
                w = pos["rem_weight"]
                g = w * pos["risk_usd"] * 4.50 - pos["notional_usd"] * w * maker_fee
                pos["realized_usd"] += g
                equity += g
                pos["exit_reason"] = "TP3_FULL"
                closed.append(pos)
                continue

            if not pos["be_active"] and not pos["tp1_hit"]:
                fav_r = ((hi - entry) / sl_dist) if side == "LONG" else ((entry - lo) / sl_dist)
                if fav_r >= 0.45:
                    be_p = entry * (1.0015 if side == "LONG" else 0.9985)
                    if (side == "LONG" and be_p > pos["sl"]) or (side == "SHORT" and be_p < pos["sl"]):
                        pos["sl"] = be_p
                        pos["be_active"] = True

            # Tier A (non-Donchian, unlocked when tp1_hit or be_active)
            if pos["eng"] != "DONCHIAN" and (pos["tp1_hit"] or pos["be_active"]):
                fav_pct = ((hi - entry) / entry * 100.0) if side == "LONG" else ((entry - lo) / entry * 100.0)
                for thresh, lk in ((10.0, 6.0), (6.0, 3.2), (3.0, 2.2), (2.0, 1.4), (1.2, 0.8)):
                    if fav_pct >= thresh:
                        t_sl = entry * (1.0 + lk / 100.0) if side == "LONG" else entry * (1.0 - lk / 100.0)
                        if (side == "LONG" and t_sl > pos["sl"]) or (side == "SHORT" and t_sl < pos["sl"]):
                            pos["sl"] = t_sl
                        break

            # Time-Stop 24h
            if not pos["tp1_hit"] and pos["age_h"] >= 24:
                cl_ex = cl * (1.0 - slip) if side == "LONG" else cl * (1.0 + slip)
                pnl_r = ((cl_ex - entry) / sl_dist) if side == "LONG" else ((entry - cl_ex) / sl_dist)
                g = pos["rem_weight"] * pos["risk_usd"] * pnl_r - pos["notional_usd"] * pos["rem_weight"] * taker_fee
                pos["realized_usd"] += g
                equity += g
                pos["exit_reason"] = "TIME_STOP_24H"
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
                cur_eq += pos["rem_weight"] * pos["risk_usd"] * pnl_r
        if cur_eq >= peak_eq:
            peak_eq = cur_eq
        else:
            dd_u = peak_eq - cur_eq
            dd_p = dd_u / peak_eq * 100.0 if peak_eq > 0 else 0.0
            max_dd_usd = max(max_dd_usd, dd_u)
            max_dd_pct = max(max_dd_pct, dd_p)

        # New setups
        used_slots = len(open_pos) + len(pending)
        if used_slots < 3 and ts in setups_by_bar:
            active_syms = {p["symbol"] for p in open_pos} | {p["symbol"] for p in pending}
            don_slots = sum(1 for p in open_pos + pending if p["eng"] == "DONCHIAN")
            for s in setups_by_bar[ts]:
                if used_slots >= 3:
                    break
                eng = s["_eng"]
                if eng not in allowed_engines:
                    continue
                if s["symbol"] in active_syms:
                    continue
                if eng == "DONCHIAN" and don_slots >= 2:
                    continue
                entry, sl = s["entry_price"], s["stop_loss"]
                sl_dist = abs(entry - sl)
                if sl_dist <= 0:
                    continue
                side = s["direction"]
                base_eq = max(0.0, equity) if compound else start_cap
                risk_usd = base_eq * risk_pct
                if risk_usd <= 0:
                    continue
                notional_usd = risk_usd / (sl_dist / entry)
                tp1_r = 1.80 if eng == "DONCHIAN" else 1.60
                pending.append({
                    "symbol": s["symbol"], "side": side, "eng": eng, "entry": entry, "sl": sl, "sl_dist": sl_dist,
                    "tp1": entry + sl_dist * tp1_r if side == "LONG" else entry - sl_dist * tp1_r,
                    "tp2": entry + sl_dist * 2.80 if side == "LONG" else entry - sl_dist * 2.80,
                    "tp3": entry + sl_dist * 4.50 if side == "LONG" else entry - sl_dist * 4.50,
                    "risk_usd": risk_usd, "notional_usd": notional_usd, "age_h": 0,
                })
                active_syms.add(s["symbol"])
                used_slots += 1
                if eng == "DONCHIAN":
                    don_slots += 1

    wins = [t for t in closed if t["realized_usd"] > 0]
    losses = [t for t in closed if t["realized_usd"] < 0]
    gw = sum(t["realized_usd"] for t in wins)
    gl = abs(sum(t["realized_usd"] for t in losses))
    pf = gw / gl if gl > 0 else 99.9
    wr = len(wins) / max(1, len(closed)) * 100.0
    net = equity - start_cap
    print(f"{label:<44} | N={len(closed):>4} (Exp={expired:>4}) | WR={wr:>5.1f}% | PF={pf:>4.2f} | Net=${net:>+9.2f} | Final=${equity:>8.2f} | MaxDD=${max_dd_usd:>8.2f} ({max_dd_pct:>5.1f}%)")


def main():
    t0 = time.time()
    data_1h, idx_1h, idx_4h, idx_2h, idx_1d = b5.load_or_download()
    sim_ts = idx_1h["BTCUSDT"][0][200:]
    setups = get_or_build_live_setups(idx_1h, idx_4h, idx_2h, idx_1d, sim_ts)

    print("=== 5Y REALISTIC BACKTEST ($5,000 CAPITAL, CURRENT LIVE METHOD v2.9.8) ===")
    run_5k(setups, data_1h, sim_ts, "1. Hybrid Only (Fixed $5k, 2.5%=$125/tr)", allowed_engines=("HYBRID",), risk_pct=0.025, compound=False)
    run_5k(setups, data_1h, sim_ts, "2. Donchian20 4H Only (Fixed $5k, 2.5%)", allowed_engines=("DONCHIAN",), risk_pct=0.025, compound=False)
    run_5k(setups, data_1h, sim_ts, "3. Combined Hybrid+Donchian (Fixed $5k, 2.0%)", allowed_engines=("HYBRID", "DONCHIAN"), risk_pct=0.020, compound=False)
    run_5k(setups, data_1h, sim_ts, "4. Combined Hybrid+Donchian (Fixed $5k, 2.5%)", allowed_engines=("HYBRID", "DONCHIAN"), risk_pct=0.025, compound=False)
    run_5k(setups, data_1h, sim_ts, "5. Combined Hybrid+Donchian (Compound $5k, 2%)", allowed_engines=("HYBRID", "DONCHIAN"), risk_pct=0.020, compound=True)
    print(f"\nDone in {time.time()-t0:.1f}s.")


if __name__ == "__main__":
    main()
