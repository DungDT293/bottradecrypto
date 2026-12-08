"""
QUANTUM-100: Custom AI-Synthesized Method for $100 Capital (Top-100 5Y Data):
Combines the verified edge of Top-100 TSMOM + ER_4H + Anti-Crowding (fr_z) + BTC Vol Shield
with faster 4H structural exits (4H EMA20 break / trailing peak stop) to lock profits faster
and cut drawdown.
"""

import math
import pickle
import time

import numpy as np

from research_100usd_hybrids_top100 import (
    IS_START_MS,
    OOS_END_MS,
    PKL_100,
    SLIPPAGE,
    SPLIT_MS,
    START_100,
    TAKER_FEE,
    fmt,
    min_notional_for,
)


def run_quantum_100(
    data, ts_start, ts_end,
    max_slots=10, target_vol=1.0, max_lev_cap=4.0, fr_z_max=2.2,
    use_4h_ema_exit=True, trail_pct=0.0, use_btc_shield=False,
):
    ts = data["timestamps"]
    symbols = data["symbols"]
    assets = data["assets"]
    ret7 = data["ret7_m"]
    ret14 = data["ret14_m"]
    btc_vol = data["btc_vol14"]
    btc_med = data["btc_vol_med180"]

    mask = np.where((ts >= ts_start) & (ts < ts_end))[0].tolist()
    days = len(mask) / 24.0
    months = days / 30.4375
    equity = START_100
    peak_mtm = START_100
    max_dd = 0.0
    positions = {}
    closed = []
    isnan = math.isnan

    for step_i, i in enumerate(mask):
        if i < 200:
            continue
        # Real 8h funding
        for sym in list(positions.keys()):
            a = assets[sym]
            fr = float(a["fr_event"][i])
            if not isnan(fr) and fr != 0.0:
                px = float(a["open"][i])
                if not isnan(px):
                    pos = positions[sym]
                    fc = (pos["qty"] * px) * fr * pos["side"]
                    equity -= fc
                    pos["fees"] += fc

        # Fast 4H structural exit & trailing peak stop
        for sym in list(positions.keys()):
            pos = positions[sym]
            a = assets[sym]
            o_px = float(a["open"][i])
            hi = float(a["high"][i])
            lo = float(a["low"][i])
            if isnan(o_px) or isnan(hi) or isnan(lo):
                continue

            exit_now = False
            ex_raw = o_px
            if trail_pct > 0:
                if pos["side"] == 1:
                    pos["pk"] = max(pos["pk"], hi)
                    tsl = pos["pk"] * (1.0 - trail_pct)
                    if lo <= tsl:
                        exit_now = True
                        ex_raw = tsl
                else:
                    pos["pk"] = min(pos["pk"], lo)
                    tsl = pos["pk"] * (1.0 + trail_pct)
                    if hi >= tsl:
                        exit_now = True
                        ex_raw = tsl

            if not exit_now and use_4h_ema_exit and a["is_4h_close"][i - 1]:
                c4 = float(a["c4_prev"][i - 1])
                e20_4 = float(a["e20_4_prev"][i - 1])
                if not isnan(c4) and not isnan(e20_4):
                    if (pos["side"] == 1 and c4 < e20_4) or (pos["side"] == -1 and c4 > e20_4):
                        exit_now = True
                        ex_raw = o_px

            if exit_now:
                ex_px = ex_raw * (1.0 - SLIPPAGE) if pos["side"] == 1 else ex_raw * (1.0 + SLIPPAGE)
                gp = pos["qty"] * (ex_px - pos["entry_px"]) * pos["side"]
                ef = (pos["qty"] * ex_px) * TAKER_FEE
                equity += (gp - ef)
                closed.append(gp - ef - pos["fees"])
                del positions[sym]

        # Entry & 1D rebalance every 4H (faster catch of newly aligned leaders) or 24H
        if step_i % 24 == 0 and equity >= 15.0:
            bv = float(btc_vol[i - 1]) if not isnan(btc_vol[i - 1]) else 0.5
            bm = float(btc_med[i - 1]) if not isnan(btc_med[i - 1]) else 0.5
            vol_scale = max(0.5, min(1.0, bm / bv)) if (use_btc_shield and bm > 0 and bv > bm) else 1.0

            desired = []
            for s_idx, sym in enumerate(symbols):
                a = assets[sym]
                if not a["active"][i - 1]:
                    continue
                o_px = float(a["open"][i])
                if isnan(o_px) or o_px <= 0:
                    continue
                r7 = float(ret7[s_idx, i - 1])
                r14 = float(ret14[s_idx, i - 1])
                c1d = float(a["c_1d"][i - 1])
                e20 = float(a["e20_1d"][i - 1])
                e50 = float(a["e50_1d"][i - 1])
                er = float(a["er_4h"][i - 1])
                frz = float(a["fr_z"][i - 1])
                c4 = float(a["c4_prev"][i - 1])
                e20_4 = float(a["e20_4_prev"][i - 1])
                if isnan(r7) or isnan(r14) or isnan(e50) or isnan(c1d):
                    continue

                sig = 0
                if r7 > 0 and r14 > 0 and c1d > e20 and e20 > e50:
                    if not use_4h_ema_exit or (not isnan(c4) and not isnan(e20_4) and c4 > e20_4):
                        sig = 1
                elif r7 < 0 and r14 < 0 and c1d < e20 and e20 < e50:
                    if not use_4h_ema_exit or (not isnan(c4) and not isnan(e20_4) and c4 < e20_4):
                        sig = -1

                if sym in positions:
                    if sig != positions[sym]["side"]:
                        cur = positions[sym]
                        ex_px = o_px * (1.0 - SLIPPAGE) if cur["side"] == 1 else o_px * (1.0 + SLIPPAGE)
                        gp = cur["qty"] * (ex_px - cur["entry_px"]) * cur["side"]
                        ef = (cur["qty"] * ex_px) * TAKER_FEE
                        equity += (gp - ef)
                        closed.append(gp - ef - cur["fees"])
                        del positions[sym]
                    else:
                        continue

                if sig != 0:
                    if not isnan(frz) and ((sig == 1 and frz > fr_z_max) or (sig == -1 and frz < -fr_z_max)):
                        continue
                    score = (abs(r7) + abs(r14)) * (er if not isnan(er) else 0.3)
                    desired.append((score, sym, sig, o_px))

            if len(positions) < max_slots and desired:
                desired.sort(reverse=True)
                for _, sym, sig, o_px in desired:
                    if len(positions) >= max_slots:
                        break
                    if sym in positions:
                        continue
                    notional = min(equity * (max_lev_cap / max_slots), (equity / max_slots) * target_vol) * vol_scale
                    if notional < min_notional_for(sym):
                        continue
                    en_px = o_px * (1.0 + SLIPPAGE) if sig == 1 else o_px * (1.0 - SLIPPAGE)
                    qty = notional / en_px
                    ef = notional * TAKER_FEE
                    equity -= ef
                    positions[sym] = {"side": sig, "qty": qty, "entry_px": en_px, "fees": ef, "pk": en_px}

        un = 0.0
        for sym, pos in positions.items():
            c = float(assets[sym]["close"][i])
            if not isnan(c):
                un += pos["qty"] * (c - pos["entry_px"]) * pos["side"]
        mtm = equity + un
        peak_mtm = max(peak_mtm, mtm)
        if peak_mtm > 0:
            max_dd = max(max_dd, (peak_mtm - mtm) / peak_mtm * 100.0)
        if mtm <= 5.0:
            equity = 0.0
            break

    wins = [p for p in closed if p > 0]
    losses = [p for p in closed if p < 0]
    pf = sum(wins) / abs(sum(losses)) if losses else 99.9
    wr = len(wins) / max(1, len(closed)) * 100.0
    mo = ((equity / START_100) ** (1.0 / months) - 1.0) * 100.0 if equity > 0 else -100.0
    day = ((equity / START_100) ** (1.0 / days) - 1.0) * 100.0 if equity > 0 else -100.0
    return {"n": len(closed), "wr": wr, "pf": pf, "eq": equity, "dd": max_dd, "mo": mo, "day": day}


def main():
    t0 = time.time()
    with open(PKL_100, "rb") as f:
        data = pickle.load(f)

    configs = [
        ("QUANTUM-A (4H-EMA20 exit, no trail, no shield)", 10, 1.0, 4.0, 2.2, True, 0.0, False),
        ("QUANTUM-B (no 4H-EMA, 10% trail, BTC shield)", 10, 1.0, 4.0, 2.2, False, 0.10, True),
        ("QUANTUM-C (no 4H-EMA, 12% trail, no shield)", 10, 1.0, 4.0, 2.5, False, 0.12, False),
        ("QUANTUM-D (Pure 1D exit, BTC shield, tv=0.9)", 10, 0.9, 3.6, 2.2, False, 0.0, True),
        ("QUANTUM-E (Pure 1D exit, tv=1.0, cap=4x)", 10, 1.0, 4.0, 2.5, False, 0.0, False),
    ]

    print("=== QUANTUM-100 SYNTHESIS TEST ($100, Top-100): IS -> OOS -> 5Y ===")
    for lbl, sl, tv, cap, frz, e4, tr, sh in configs:
        r_is = run_quantum_100(data, IS_START_MS, SPLIT_MS, sl, tv, cap, frz, e4, tr, sh)
        r_oos = run_quantum_100(data, SPLIT_MS, OOS_END_MS, sl, tv, cap, frz, e4, tr, sh)
        r_5y = run_quantum_100(data, IS_START_MS, OOS_END_MS, sl, tv, cap, frz, e4, tr, sh)
        print(f"--- {lbl} ---")
        print("  " + fmt("IS  (21-12->24-07)", r_is))
        print("  " + fmt("OOS (24-07->26-11)", r_oos))
        print("  " + fmt("5Y  (21-12->26-11)", r_5y))

    print(f"\nDone in {time.time()-t0:.1f}s.")


if __name__ == "__main__":
    main()
