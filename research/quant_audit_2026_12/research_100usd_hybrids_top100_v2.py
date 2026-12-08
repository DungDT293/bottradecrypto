"""
Refined Top-100 Multi-Factor TSMOM + BTC Vol Shield + Slot Diversification for $100:
Goal: Keep the ~+3.8%/mo (+842% 5Y) alpha from Top100-TSMOM while cutting MaxDD from 64% down to <= 45%.
"""

import math
import pickle
import time
from pathlib import Path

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


def run_top100_shielded(
    data, ts_start, ts_end,
    max_slots=12, target_vol=0.85, max_lev_cap=3.5, fr_z_max=2.0,
    use_btc_vol_shield=True, use_er_rank=True, rebal_hours=24,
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

        if step_i % rebal_hours == 0 and equity >= 15.0:
            bv = float(btc_vol[i - 1]) if not isnan(btc_vol[i - 1]) else 0.5
            bm = float(btc_med[i - 1]) if not isnan(btc_med[i - 1]) else 0.5
            vol_scale = 1.0
            if use_btc_vol_shield and bm > 0 and bv > bm:
                # Smoothly scale down leverage when BTC 14d vol spikes above 180d median
                vol_scale = max(0.45, min(1.0, bm / bv))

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
                if isnan(r7) or isnan(r14) or isnan(e50) or isnan(c1d):
                    continue

                sig = 0
                if r7 > 0 and r14 > 0 and c1d > e20 and e20 > e50:
                    sig = 1
                elif r7 < 0 and r14 < 0 and c1d < e20 and e20 < e50:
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
                    score = (abs(r7) + abs(r14)) * ((er if not isnan(er) else 0.3) if use_er_rank else 1.0)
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
                    positions[sym] = {"side": sig, "qty": qty, "entry_px": en_px, "fees": ef}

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
        ("Top100 s=10 tv=0.80 cap=3.2x +BTCVolShield", 10, 0.80, 3.2, 2.0, True),
        ("Top100 s=12 tv=0.90 cap=3.6x +BTCVolShield", 12, 0.90, 3.6, 2.0, True),
        ("Top100 s=12 tv=1.00 cap=4.0x +BTCVolShield", 12, 1.00, 4.0, 2.0, True),
        ("Top100 s=14 tv=1.00 cap=4.0x +BTCVolShield", 14, 1.00, 4.0, 2.0, True),
        ("Top100 s=12 tv=0.85 cap=3.5x NoShield", 12, 0.85, 3.5, 2.5, False),
    ]

    print("=== REFINED TOP-100 HYBRID: IS -> OOS -> 5Y ===")
    for lbl, sl, tv, cap, frz, sh in configs:
        r_is = run_top100_shielded(data, IS_START_MS, SPLIT_MS, sl, tv, cap, frz, sh, True, 24)
        r_oos = run_top100_shielded(data, SPLIT_MS, OOS_END_MS, sl, tv, cap, frz, sh, True, 24)
        r_5y = run_top100_shielded(data, IS_START_MS, OOS_END_MS, sl, tv, cap, frz, sh, True, 24)
        print(f"--- {lbl} ---")
        print("  " + fmt("IS  (21-12->24-07)", r_is))
        print("  " + fmt("OOS (24-07->26-11)", r_oos))
        print("  " + fmt("5Y  (21-12->26-11)", r_5y))

    print(f"\nDone in {time.time()-t0:.1f}s.")


if __name__ == "__main__":
    main()
