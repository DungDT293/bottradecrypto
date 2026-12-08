"""
AI-Synthesized 'Human Discretionary Impulse Leader' Strategy for $100 Capital (Top-100 5Y Data):
Codifies what skilled manual traders actually do into strict zero-lookahead rules:
  1. Scan ALL 100 coins: pick ONLY top 1-2 cleanest momentum leaders (high |chg_24h| + er_4h > 0.35 + 1D EMA20/50 trend).
  2. BTC Alignment: only Long when BTC 7d/24h trend is >= 0, Short when <= 0.
  3. Anti-Crowding Funding: skip if fr_z > 2.0 (Long) or < -2.0 (Short).
  4. Execution: Maker Limit Pullback (0.3% dip, 0.02% fee) OR Momentum Break + Quick TP1 (50% off at +1.5R / +2.5% + move SL to Breakeven) + Trail runner!
  5. Concentrated sizing (1-2 slots, 2x-3x leverage/slot) so winning days hit +$3 to +$10 on $100.
"""

import math
import pickle
import time
from pathlib import Path

import numpy as np

from research_100usd_hybrids_top100 import (
    IS_START_MS,
    MAKER_FEE,
    OOS_END_MS,
    PKL_100,
    SLIPPAGE,
    SPLIT_MS,
    START_100,
    TAKER_FEE,
    min_notional_for,
)


def run_ai_impulse_leader(
    data, ts_start, ts_end,
    max_slots=2, slot_lev=2.5, sl_pct=0.03, tp1_pct=0.04, tp2_pct=0.10,
    er_min=0.35, pullback_pct=0.003, btc_align=True, use_be=True,
    max_hold_h=48,
):
    ts = data["timestamps"]
    symbols = data["symbols"]
    assets = data["assets"]
    ret7 = data["ret7_m"]
    btc_r = data["btc_r"]

    mask = np.where((ts >= ts_start) & (ts < ts_end))[0].tolist()
    days = len(mask) / 24.0
    months = days / 30.4375
    equity = START_100
    peak_mtm = START_100
    max_dd = 0.0
    positions = {}
    pending = []
    closed = []
    win_days = 0
    big_days_3usd = 0
    day_start_eq = START_100
    isnan = math.isnan

    for step_i, i in enumerate(mask):
        if i < 200:
            continue
        if step_i > 0 and step_i % 24 == 0:
            # Track daily PnL on $100-normalized or actual equity
            cur_mtm = equity + sum(
                p["qty"] * (float(assets[s]["close"][i]) - p["entry_px"]) * p["side"]
                for s, p in positions.items()
                if not isnan(float(assets[s]["close"][i]))
            )
            dpnl = cur_mtm - day_start_eq
            if dpnl > 0:
                win_days += 1
            if dpnl >= 3.0:
                big_days_3usd += 1
            day_start_eq = cur_mtm

        # Real funding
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

        # Fill maker limit orders if pullback_pct > 0
        if pending and equity >= 15.0:
            for sym, side, lim_px, notional in pending:
                if len(positions) >= max_slots or sym in positions:
                    continue
                a = assets[sym]
                hi, lo, op = float(a["high"][i]), float(a["low"][i]), float(a["open"][i])
                if isnan(hi) or isnan(lo) or isnan(op):
                    continue
                filled = (lo <= lim_px and op >= lim_px) if side == 1 else (hi >= lim_px and op <= lim_px)
                if filled:
                    qty = notional / lim_px
                    ef = notional * MAKER_FEE
                    equity -= ef
                    sl_px = lim_px * (1.0 - sl_pct) if side == 1 else lim_px * (1.0 + sl_pct)
                    tp1_px = lim_px * (1.0 + tp1_pct) if side == 1 else lim_px * (1.0 - tp1_pct)
                    tp2_px = lim_px * (1.0 + tp2_pct) if side == 1 else lim_px * (1.0 - tp2_pct)
                    positions[sym] = {
                        "side": side, "qty": qty, "entry_px": lim_px, "fees": ef,
                        "sl": sl_px, "tp1": tp1_px, "tp2": tp2_px, "tp1_done": False, "age": 0,
                    }
            pending = []

        # Manage open positions
        for sym in list(positions.keys()):
            pos = positions[sym]
            pos["age"] += 1
            a = assets[sym]
            hi, lo, op = float(a["high"][i]), float(a["low"][i]), float(a["open"][i])
            if isnan(hi) or isnan(lo) or isnan(op):
                continue

            # Partial TP1 (50% off + BE lock)
            if not pos["tp1_done"]:
                hit_tp1 = (hi >= pos["tp1"]) if pos["side"] == 1 else (lo <= pos["tp1"])
                if hit_tp1:
                    half_q = pos["qty"] * 0.5
                    gp1 = half_q * (pos["tp1"] - pos["entry_px"]) * pos["side"]
                    ef1 = (half_q * pos["tp1"]) * MAKER_FEE
                    equity += (gp1 - ef1)
                    pos["qty"] -= half_q
                    pos["fees"] += ef1
                    pos["tp1_done"] = True
                    pos["realized_part"] = gp1 - ef1
                    if use_be:
                        pos["sl"] = pos["entry_px"]

            hit_sl = (lo <= pos["sl"]) if pos["side"] == 1 else (hi >= pos["sl"])
            hit_tp2 = (hi >= pos["tp2"]) if pos["side"] == 1 else (lo <= pos["tp2"])
            stale = pos["age"] >= max_hold_h
            if hit_sl or hit_tp2 or stale:
                if hit_sl:
                    ex_px = pos["sl"] * (1.0 - SLIPPAGE) if pos["side"] == 1 else pos["sl"] * (1.0 + SLIPPAGE)
                    fee_r = TAKER_FEE
                elif hit_tp2:
                    ex_px = pos["tp2"]
                    fee_r = MAKER_FEE
                else:
                    ex_px = op * (1.0 - SLIPPAGE) if pos["side"] == 1 else op * (1.0 + SLIPPAGE)
                    fee_r = TAKER_FEE
                gp = pos["qty"] * (ex_px - pos["entry_px"]) * pos["side"]
                ef = (pos["qty"] * ex_px) * fee_r
                equity += (gp - ef)
                total_trade_pnl = pos.get("realized_part", 0.0) + gp - ef - pos["fees"]
                closed.append(total_trade_pnl)
                del positions[sym]

        # Scan on 4H closes (bar i-1) for fresh human-style impulse leaders
        if len(positions) < max_slots and equity >= 15.0:
            br = float(btc_r[i - 1]) if not isnan(btc_r[i - 1]) else 0.0
            candidates = []
            for s_idx, sym in enumerate(symbols):
                if sym in positions:
                    continue
                a = assets[sym]
                if not a["active"][i - 1] or not a["is_4h_close"][i - 1]:
                    continue
                o_px = float(a["open"][i])
                if isnan(o_px) or o_px <= 0:
                    continue
                chg24 = float(a["chg_24h"][i - 1])
                r7 = float(ret7[s_idx, i - 1])
                c1d = float(a["c_1d"][i - 1])
                e20 = float(a["e20_1d"][i - 1])
                e50 = float(a["e50_1d"][i - 1])
                er = float(a["er_4h"][i - 1])
                frz = float(a["fr_z"][i - 1])
                if isnan(chg24) or isnan(r7) or isnan(e50) or isnan(er) or er < er_min:
                    continue

                side = 0
                if chg24 > 0.02 and r7 > 0.03 and c1d > e20 and e20 > e50:
                    if (not btc_align or br >= -0.01) and (isnan(frz) or frz < 2.0):
                        side = 1
                elif chg24 < -0.02 and r7 < -0.03 and c1d < e20 and e20 < e50:
                    if (not btc_align or br <= 0.01) and (isnan(frz) or frz > -2.0):
                        side = -1
                if side != 0:
                    candidates.append((abs(chg24) * er, sym, side, o_px))

            if candidates:
                candidates.sort(reverse=True)
                for _, sym, side, o_px in candidates[: max_slots - len(positions)]:
                    notional = equity * slot_lev
                    if notional < min_notional_for(sym):
                        continue
                    if pullback_pct > 0:
                        lim_px = o_px * (1.0 - pullback_pct) if side == 1 else o_px * (1.0 + pullback_pct)
                        pending.append((sym, side, lim_px, notional))
                    else:
                        en_px = o_px * (1.0 + SLIPPAGE) if side == 1 else o_px * (1.0 - SLIPPAGE)
                        qty = notional / en_px
                        ef = notional * TAKER_FEE
                        equity -= ef
                        sl_px = en_px * (1.0 - sl_pct) if side == 1 else en_px * (1.0 + sl_pct)
                        tp1_px = en_px * (1.0 + tp1_pct) if side == 1 else en_px * (1.0 - tp1_pct)
                        tp2_px = en_px * (1.0 + tp2_pct) if side == 1 else en_px * (1.0 - tp2_pct)
                        positions[sym] = {
                            "side": side, "qty": qty, "entry_px": en_px, "fees": ef,
                            "sl": sl_px, "tp1": tp1_px, "tp2": tp2_px, "tp1_done": False, "age": 0,
                        }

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
    return {"n": len(closed), "wr": wr, "pf": pf, "eq": equity, "dd": max_dd, "mo": mo, "day": day, "days3": big_days_3usd}


def fmt(lbl, r):
    return f"{lbl:<46} | N={r['n']:>4} | WR={r['wr']:>4.1f}% | PF={r['pf']:>4.2f} | Eq=${r['eq']:>7.2f} | {r['day']:>+5.2f}%/d | {r['mo']:>+5.2f}%/mo | DD={r['dd']:>4.1f}% | Days>=$3:{r['days3']}"


def main():
    t0 = time.time()
    with open(PKL_100, "rb") as f:
        data = pickle.load(f)

    configs = [
        ("AI-Impulse Maker0.3% s=2 2.5x SL3/TP4/10", 2, 2.5, 0.03, 0.04, 0.10, 0.35, 0.003, True, True, 48),
        ("AI-Impulse Maker0.5% s=2 2.5x SL4/TP5/12", 2, 2.5, 0.04, 0.05, 0.12, 0.35, 0.005, True, True, 72),
        ("AI-Impulse Taker     s=2 2.0x SL4/TP5/14", 2, 2.0, 0.04, 0.05, 0.14, 0.35, 0.0, True, True, 72),
        ("AI-Impulse Maker0.3% s=3 2.0x SL5/TP6/15", 3, 2.0, 0.05, 0.06, 0.15, 0.30, 0.003, True, False, 96),
        ("AI-Impulse Taker     s=3 1.5x SL6/TP8/20", 3, 1.5, 0.06, 0.08, 0.20, 0.30, 0.0, True, False, 120),
    ]

    print("=== AI-SYNTHESIZED HUMAN IMPULSE LEADER ($100, Top-100): IS (21-12 -> 24-07) ===")
    passers = []
    for c in configs:
        lbl = c[0]
        r_is = run_ai_impulse_leader(data, IS_START_MS, SPLIT_MS, *c[1:])
        ok = r_is["pf"] >= 1.15 and r_is["eq"] > START_100 and r_is["dd"] <= 55.0
        print(f"[{'PASS' if ok else 'FAIL'}] {fmt(lbl, r_is)}")
        if ok:
            passers.append((lbl, c[1:], r_is))

    print(f"\n=== OOS & 5Y FOR {len(passers)} PASSERS ===")
    for lbl, args, r_is in passers:
        r_oos = run_ai_impulse_leader(data, SPLIT_MS, OOS_END_MS, *args)
        r_5y = run_ai_impulse_leader(data, IS_START_MS, OOS_END_MS, *args)
        print(f"--- {lbl} ---")
        print("  " + fmt("IS ", r_is))
        print("  " + fmt("OOS", r_oos))
        print("  " + fmt("5Y ", r_5y))

    print(f"\nDone in {time.time()-t0:.1f}s.")


if __name__ == "__main__":
    main()
