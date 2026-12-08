"""
Reddit / Telegram / Quant Community Strategies Tested for $100 Capital:
  1. Futures Grid Bot (Neutral 10-grid & 16-grid on fresh 15m 2025-2026 data, 0.02% Maker fee, capped leverage)
  2. Asian Range Liquidity Sweep Reclaim (00:00-07:00 UTC box -> London/NY sweep fade) on 15m data
  3. Asian Range Breakout (00:00-07:00 UTC box -> London/NY momentum breakout) on 15m data
  4. SuperTrend 4H (10, 3.0) on 5Y data (2021-12 -> 2026-12)
"""

import math
import pickle
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

sys.path.insert(0, r"C:\Users\Admin\.gemini\antigravity\brain\b36a7952-7554-4de1-b206-08e4a3e6f1f3\scratch")
sys.path.insert(0, r"d:\TOOL DUNG CODE\bottradecrypto\research\quant_audit_2026_12")

from research_100usd_15m_fresh import CACHE_15M, END_MS, SLIPPAGE, SPLIT_15M_MS, START_100, START_MS, SYMBOLS_6, TAKER_FEE, prepare_15m
from research_100usd_expanded import LOW_MIN_ALTS, calc_cagr_monthly
from subagent_intraday_breakout import IS_START_TS, OOS_END_TS, SPLIT_TS, prepare_data


def run_futures_grid_15m(
    ts_arr, sym_data, sym="SOLUSDT", ts_start=START_MS, ts_end=END_MS,
    n_grids=12, half_range_pct=0.08, lev=2.0, maker_fee=0.0002, stop_and_recenter=True,
):
    """
    Neutral Arithmetic Futures Grid on 15m bars:
    - Splits equity * lev across n_grids around center price.
    - Buys when price drops across a grid level, sells when price rises across next level.
    - If price breaks out of [center*(1-half_range), center*(1+half_range)]:
      if stop_and_recenter=True: closes inventory at taker+slippage, resets grid at new price.
      if stop_and_recenter=False: holds until liquidation (equity <= $5) or price returns.
    """
    mask = np.where((ts_arr >= ts_start) & (ts_arr < ts_end))[0]
    days = len(mask) / 96.0
    months = days / 30.4375
    d = sym_data[sym]
    equity = START_100
    peak_mtm = START_100
    max_dd = 0.0
    trades = 0
    wins = 0
    recenters = 0

    def init_grid(center_px, eq):
        lo = center_px * (1.0 - half_range_pct)
        hi = center_px * (1.0 + half_range_pct)
        levels = np.linspace(lo, hi, n_grids + 1)
        qty_per_grid = (eq * lev) / n_grids / center_px
        return lo, hi, levels, qty_per_grid

    start_idx = mask[0]
    center = float(d["o"][start_idx])
    lo, hi, levels, qty_g = init_grid(center, equity)
    # Track net inventory qty & avg cost; neutral grid starts with 0 inventory, places buys below & sells above
    inv_qty = 0.0
    avg_cost = center
    last_lvl = int(np.searchsorted(levels, center)) - 1

    for step_i, idx in enumerate(mask):
        h = float(d["h"][idx])
        l = float(d["l"][idx])
        c = float(d["c"][idx])
        if math.isnan(c):
            continue

        # Funding every 8h (32 bars)
        if step_i % 32 == 0 and abs(inv_qty) > 0:
            equity -= abs(inv_qty) * c * 0.0001

        # Check range break
        if c < lo or c > hi:
            if stop_and_recenter:
                # Close floating inventory at taker + slippage
                if abs(inv_qty) > 0:
                    ex_px = c * (1.0 - SLIPPAGE) if inv_qty > 0 else c * (1.0 + SLIPPAGE)
                    pnl = inv_qty * (ex_px - avg_cost)
                    fee = abs(inv_qty) * ex_px * TAKER_FEE
                    equity += pnl - fee
                    trades += 1
                    if pnl - fee > 0:
                        wins += 1
                    inv_qty = 0.0
                recenters += 1
                if equity <= 10.0:
                    equity = 0.0
                    break
                lo, hi, levels, qty_g = init_grid(c, equity)
                last_lvl = int(np.searchsorted(levels, c)) - 1
        else:
            # Check grid crossings inside [l, h]
            new_lvl = int(np.searchsorted(levels, c)) - 1
            new_lvl = max(0, min(n_grids - 1, new_lvl))
            if new_lvl != last_lvl:
                step_dir = 1 if new_lvl > last_lvl else -1
                for lvl_i in range(last_lvl, new_lvl, step_dir):
                    fill_px = float(levels[lvl_i + (1 if step_dir > 0 else 0)])
                    fee = qty_g * fill_px * maker_fee
                    equity -= fee
                    if step_dir < 0:
                        # Price dropped -> Buy qty_g
                        if inv_qty < 0:
                            closed_q = min(abs(inv_qty), qty_g)
                            pnl = closed_q * (avg_cost - fill_px)
                            equity += pnl
                            trades += 1
                            if pnl > 0:
                                wins += 1
                            inv_qty += qty_g
                            if inv_qty > 0:
                                avg_cost = fill_px
                        else:
                            avg_cost = (inv_qty * avg_cost + qty_g * fill_px) / (inv_qty + qty_g)
                            inv_qty += qty_g
                    else:
                        # Price rose -> Sell qty_g
                        if inv_qty > 0:
                            closed_q = min(inv_qty, qty_g)
                            pnl = closed_q * (fill_px - avg_cost)
                            equity += pnl
                            trades += 1
                            if pnl > 0:
                                wins += 1
                            inv_qty -= qty_g
                            if inv_qty < 0:
                                avg_cost = fill_px
                        else:
                            avg_cost = (abs(inv_qty) * avg_cost + qty_g * fill_px) / (abs(inv_qty) + qty_g)
                            inv_qty -= qty_g
                last_lvl = new_lvl

        mtm = equity + inv_qty * (c - avg_cost)
        peak_mtm = max(peak_mtm, mtm)
        if peak_mtm > 0:
            max_dd = max(max_dd, (peak_mtm - mtm) / peak_mtm * 100.0)
        if mtm <= 5.0:
            equity = 0.0
            break

    final_mtm = equity + inv_qty * (float(d["c"][mask[-1]]) - avg_cost) if equity > 0 else 0.0
    wr = wins / max(1, trades) * 100.0
    mo = calc_cagr_monthly(final_mtm, months)
    day = ((final_mtm / START_100) ** (1.0 / days) - 1.0) * 100.0 if final_mtm > 0 else -100.0
    return {"n": trades, "rec": recenters, "wr": wr, "eq": final_mtm, "dd": max_dd, "mo": mo, "day": day}


def run_asian_session_15m(
    ts_arr, sym_data, ts_start, ts_end, mode="sweep",
    rr=2.0, max_slots=3, risk_pct=0.03, max_slot_lev=2.0,
):
    """
    Asian Range (00:00-07:00 UTC) Liquidity Sweep Reclaim OR Breakout (07:00-20:00 UTC).
    Zero lookahead: trades on bar idx using bar idx-1 close & Asian box from current day's 00:00-07:00 UTC.
    """
    mask = np.where((ts_arr >= ts_start) & (ts_arr < ts_end))[0]
    days = len(mask) / 96.0
    months = days / 30.4375
    equity = START_100
    peak_mtm = START_100
    max_dd = 0.0
    positions = {}
    closed = []
    isnan = math.isnan

    # Precompute UTC day and hour
    hours = np.array([datetime.fromtimestamp(t / 1000, tz=timezone.utc).hour for t in ts_arr])
    day_ids = ts_arr // (86400 * 1000)

    asian_box = {s: {"day": -1, "hi": np.nan, "lo": np.nan, "done": False} for s in SYMBOLS_6}

    for step_i, idx in enumerate(mask):
        if idx < 100:
            continue
        if step_i % 32 == 0 and positions:
            for sym, pos in positions.items():
                o_px = sym_data[sym]["o"][idx]
                if not isnan(o_px):
                    fc = (pos["qty"] * o_px) * 0.0001
                    equity -= fc
                    pos["entry_fee"] += fc

        k = idx - 1
        hr = int(hours[k])
        did = int(day_ids[k])

        candidates = []
        for sym in SYMBOLS_6:
            d = sym_data[sym]
            o_px = float(d["o"][idx])
            if isnan(o_px):
                continue
            c = float(d["c"][k])
            h = float(d["h"][k])
            l = float(d["l"][k])
            atr = float(d["atr"][k])

            # Update Asian box during 00:00-06:45 UTC
            bx = asian_box[sym]
            if did != bx["day"]:
                bx["day"] = did
                bx["hi"] = h if hr < 7 else np.nan
                bx["lo"] = l if hr < 7 else np.nan
                bx["done"] = False
            elif hr < 7:
                bx["hi"] = h if isnan(bx["hi"]) else max(bx["hi"], h)
                bx["lo"] = l if isnan(bx["lo"]) else min(bx["lo"], l)

            if sym in positions:
                pos = positions[sym]
                hit_sl = (l <= pos["sl"]) if pos["side"] == 1 else (h >= pos["sl"])
                hit_tp = (h >= pos["tp"]) if pos["side"] == 1 else (l <= pos["tp"])
                eod = (hr >= 21)
                if hit_sl or hit_tp or eod:
                    if pos["side"] == 1:
                        ex_raw = pos["sl"] if hit_sl else (pos["tp"] if hit_tp else o_px)
                        ex_px = ex_raw * (1.0 - SLIPPAGE)
                    else:
                        ex_raw = pos["sl"] if hit_sl else (pos["tp"] if hit_tp else o_px)
                        ex_px = ex_raw * (1.0 + SLIPPAGE)
                    gp = pos["qty"] * (ex_px - pos["entry_px"]) * pos["side"]
                    ef = (pos["qty"] * ex_px) * TAKER_FEE
                    equity += (gp - ef)
                    closed.append(gp - ef - pos["entry_fee"])
                    del positions[sym]
                continue

            if hr >= 7 and hr < 18 and not bx["done"] and not isnan(bx["hi"]) and not isnan(atr) and atr > 0:
                rng = bx["hi"] - bx["lo"]
                if rng <= 0 or rng / o_px < 0.004:
                    continue
                if mode == "sweep":
                    # Wick swept below Asian low and closed back inside
                    if l < bx["lo"] and c > bx["lo"]:
                        sl_d = max(atr, c - l)
                        candidates.append((rng / atr, sym, 1, sl_d, o_px))
                        bx["done"] = True
                    elif h > bx["hi"] and c < bx["hi"]:
                        sl_d = max(atr, h - c)
                        candidates.append((rng / atr, sym, -1, sl_d, o_px))
                        bx["done"] = True
                elif mode == "breakout":
                    if c > bx["hi"]:
                        sl_d = max(atr, rng * 0.5)
                        candidates.append(((c - bx["hi"]) / atr, sym, 1, sl_d, o_px))
                        bx["done"] = True
                    elif c < bx["lo"]:
                        sl_d = max(atr, rng * 0.5)
                        candidates.append(((bx["lo"] - c) / atr, sym, -1, sl_d, o_px))
                        bx["done"] = True

        if len(positions) < max_slots and candidates and equity >= 10.0:
            candidates.sort(reverse=True)
            for _, sym, side, sl_d, o_px in candidates:
                if len(positions) >= max_slots:
                    break
                sl_pct = min(0.06, max(0.006, sl_d / o_px))
                notional = min(equity * max_slot_lev, (equity * risk_pct) / sl_pct)
                if notional < 5.0:
                    continue
                en_px = o_px * (1.0 + SLIPPAGE) if side == 1 else o_px * (1.0 - SLIPPAGE)
                qty = notional / en_px
                ef = notional * TAKER_FEE
                equity -= ef
                sl_px = en_px * (1.0 - sl_pct) if side == 1 else en_px * (1.0 + sl_pct)
                tp_px = en_px * (1.0 + rr * sl_pct) if side == 1 else en_px * (1.0 - rr * sl_pct)
                positions[sym] = {"side": side, "qty": qty, "entry_px": en_px, "entry_fee": ef, "sl": sl_px, "tp": tp_px}

        un = sum(p["qty"] * (sym_data[s]["c"][idx] - p["entry_px"]) * p["side"] for s, p in positions.items())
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
    mo = calc_cagr_monthly(equity, months)
    day = ((equity / START_100) ** (1.0 / days) - 1.0) * 100.0 if equity > 0 else -100.0
    return {"n": len(closed), "wr": wr, "pf": pf, "eq": equity, "dd": max_dd, "mo": mo, "day": day}


def run_supertrend_4h(
    master_ts, sym_data, symbols, ts_start, ts_end,
    mult=3.0, max_slots=4, risk_pct=0.03, max_slot_lev=1.5,
):
    """4H SuperTrend(20, mult) flip-based trend following on $100 (5Y)."""
    # Precompute SuperTrend on 4H closed bars
    st_dir = {}
    for sym in symbols:
        d = sym_data[sym]
        h, l, c, atr = d["h4"], d["l4"], d["c4"], d["atr4h_20"]
        n = len(c)
        direction = np.ones(n, dtype=np.int8)
        up = np.zeros(n)
        dn = np.zeros(n)
        for i in range(25, n):
            hl2 = 0.5 * (h[i] + l[i])
            bu = hl2 + mult * atr[i]
            bd = hl2 - mult * atr[i]
            up[i] = bu if (bu < up[i - 1] or c[i - 1] > up[i - 1]) else up[i - 1]
            dn[i] = bd if (bd > dn[i - 1] or c[i - 1] < dn[i - 1]) else dn[i - 1]
            if direction[i - 1] == 1 and c[i] < dn[i]:
                direction[i] = -1
            elif direction[i - 1] == -1 and c[i] > up[i]:
                direction[i] = 1
            else:
                direction[i] = direction[i - 1]
        st_dir[sym] = direction

    mask = np.where((master_ts >= ts_start) & (master_ts < ts_end))[0].tolist()
    days = len(mask) / 24.0
    months = days / 30.4375
    equity = START_100
    peak_mtm = START_100
    max_dd = 0.0
    positions = {}
    closed = []
    last_j = {}
    isnan = math.isnan

    for step_i, m_idx in enumerate(mask):
        if step_i % 8 == 0 and positions:
            for sym, pos in positions.items():
                o_px = sym_data[sym]["m_o1"][m_idx]
                if not isnan(o_px):
                    fc = (pos["qty"] * o_px) * 0.0001
                    equity -= fc
                    pos["entry_fee"] += fc

        for sym in symbols:
            d = sym_data[sym]
            j = d["m_4h_closed"][m_idx]
            if j == last_j.get(sym, -1) or j < 30:
                continue
            last_j[sym] = j
            o_px = d["m_o1"][m_idx]
            if isnan(o_px):
                continue
            cur_d = int(st_dir[sym][j])
            prev_d = int(st_dir[sym][j - 1])

            if sym in positions:
                pos = positions[sym]
                if cur_d != pos["side"]:
                    ex_px = o_px * (1.0 - SLIPPAGE) if pos["side"] == 1 else o_px * (1.0 + SLIPPAGE)
                    gp = pos["qty"] * (ex_px - pos["entry_px"]) * pos["side"]
                    ef = (pos["qty"] * ex_px) * TAKER_FEE
                    equity += (gp - ef)
                    closed.append(gp - ef - pos["entry_fee"])
                    del positions[sym]
                continue

            if cur_d != prev_d and len(positions) < max_slots and equity >= 10.0:
                atr = float(d["atr4h_20"][j])
                if isnan(atr) or atr <= 0:
                    continue
                sl_pct = min(0.12, max(0.03, (mult * atr) / o_px))
                notional = min(equity * max_slot_lev, (equity * risk_pct) / sl_pct)
                min_req = 20.0 if sym in ("ETHUSDT", "BNBUSDT") else 5.0
                if notional < min_req:
                    continue
                en_px = o_px * (1.0 + SLIPPAGE) if cur_d == 1 else o_px * (1.0 - SLIPPAGE)
                qty = notional / en_px
                ef = notional * TAKER_FEE
                equity -= ef
                positions[sym] = {"side": cur_d, "qty": qty, "entry_px": en_px, "entry_fee": ef}

        un = sum(
            p["qty"] * (sym_data[s]["m_c1"][m_idx] - p["entry_px"]) * p["side"]
            for s, p in positions.items()
            if not isnan(sym_data[s]["m_c1"][m_idx])
        )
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
    mo = calc_cagr_monthly(equity, months)
    day = ((equity / START_100) ** (1.0 / days) - 1.0) * 100.0 if equity > 0 else -100.0
    return {"n": len(closed), "wr": wr, "pf": pf, "eq": equity, "dd": max_dd, "mo": mo, "day": day}


def main():
    t0 = time.time()
    with open(CACHE_15M, "rb") as f:
        raw_15m = pickle.load(f)
    ts15, sd15 = prepare_15m(raw_15m)

    print("=== 1. REDDIT/TELE FUTURES GRID BOT (15m 2025-01 -> 2026-12 | 0.02% Maker Fee) ===")
    for sym in ["SOLUSDT", "XRPUSDT", "DOGEUSDT"]:
        for rng, ng, lv, rec in [(0.08, 12, 2.0, True), (0.12, 16, 2.0, True), (0.10, 12, 3.0, False)]:
            r = run_futures_grid_15m(ts15, sd15, sym, START_MS, END_MS, ng, rng, lv, 0.0002, rec)
            tag = "ReCenter" if rec else "NoSL    "
            print(f"Grid {sym:<7} {tag} +- {rng*100:.0f}% g={ng} {lv:.0f}x | N={r['n']:>4} (Rec={r['rec']:>2}) | WR={r['wr']:>4.1f}% | Eq=${r['eq']:>6.2f} | {r['day']:>+5.2f}%/d | {r['mo']:>+5.2f}%/mo | DD={r['dd']:>4.1f}%")

    print("\n=== 2. ASIAN RANGE SWEEP & BREAKOUT (15m 2025-01 -> 2026-12 | 0.20% RT + Funding) ===")
    for mode, rr in [("sweep", 2.0), ("sweep", 3.0), ("breakout", 2.0), ("breakout", 2.5)]:
        r = run_asian_session_15m(ts15, sd15, START_MS, END_MS, mode, rr, 3, 0.03, 2.0)
        print(f"Asian-{mode:<8} RR={rr:.1f}            | N={r['n']:>4} | WR={r['wr']:>4.1f}% | PF={r['pf']:>4.2f} | Eq=${r['eq']:>6.2f} | {r['day']:>+5.2f}%/d | {r['mo']:>+5.2f}%/mo | DD={r['dd']:>4.1f}%")

    print("\n=== 3. SUPERTREND 4H ON $100 (5Y 2021-12 -> 2026-12 | 0.20% RT + Funding) ===")
    ts5y, sd5y = prepare_data()
    for mult, slt, rp in [(3.0, 4, 0.03), (3.5, 4, 0.03), (4.0, 3, 0.03)]:
        r_is = run_supertrend_4h(ts5y, sd5y, LOW_MIN_ALTS, IS_START_TS, SPLIT_TS, mult, slt, rp, 1.5)
        r_oos = run_supertrend_4h(ts5y, sd5y, LOW_MIN_ALTS, SPLIT_TS, OOS_END_TS, mult, slt, rp, 1.5)
        r_5y = run_supertrend_4h(ts5y, sd5y, LOW_MIN_ALTS, IS_START_TS, OOS_END_TS, mult, slt, rp, 1.5)
        print(f"--- SuperTrend 4H mult={mult} slots={slt} r={rp*100:.0f}% ---")
        for tag, rr in [("IS ", r_is), ("OOS", r_oos), ("5Y ", r_5y)]:
            print(f"  {tag} | N={rr['n']:>4} | WR={rr['wr']:>4.1f}% | PF={rr['pf']:>4.2f} | Eq=${rr['eq']:>6.2f} | {rr['day']:>+5.2f}%/d | {rr['mo']:>+5.2f}%/mo | DD={rr['dd']:>4.1f}%")

    print(f"\nDone in {time.time()-t0:.1f}s.")


if __name__ == "__main__":
    main()
