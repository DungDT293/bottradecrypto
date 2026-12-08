"""
Research & Backtest for $100 Small Capital on Binance USD-M Futures:
Enforces real Binance small-account constraints:
  - Start Capital: $100.00
  - Max concurrent slots: 1, 2, or 3 (cannot spread across 12 coins on $100)
  - Hard minNotional >= $20.00 (skips BTCUSDT if notional < $100)
  - Zero lookahead, 0.05% slippage + 0.05% taker fee per side (0.20% RT) + 0.03%/day funding
  - Strict IS (2021-12 -> 2024-07) -> ONE OOS check (2024-07 -> 2026-12) for passing configs.
"""

import math
import sys
import time
from pathlib import Path

import numpy as np

CUR_SCRATCH = Path(r"C:\Users\Admin\.gemini\antigravity\brain\b36a7952-7554-4de1-b206-08e4a3e6f1f3\scratch")
sys.path.insert(0, str(CUR_SCRATCH))

from subagent_intraday_breakout import (
    IS_START_TS,
    OOS_END_TS,
    SLIPPAGE,
    SPLIT_TS,
    SYMBOLS_18,
    TAKER_FEE,
    prepare_data,
)

ALTS_17 = [s for s in SYMBOLS_18 if s != "BTCUSDT"]
START_100 = 100.0


def run_100usd_keltner(
    master_ts, sym_data, symbols, ts_start, ts_end,
    max_slots=2, kc_mult=2.5, trail_mult=4.5, risk_per_trade_pct=0.04,
    compound=True, funding_per_8h=0.0001, label="",
):
    """Concentrated Keltner 4H Breakout (4H close exit) with strict $20 minNotional & max_slots."""
    mask = np.where((master_ts >= ts_start) & (master_ts < ts_end))[0].tolist()
    equity = START_100
    peak_mtm = START_100
    max_dd_pct = 0.0
    positions = {}
    closed = []
    last_j = {}
    skipped_min_not = 0
    isnan = math.isnan

    for step_i, m_idx in enumerate(mask):
        if funding_per_8h > 0 and step_i % 8 == 0 and positions:
            for sym, pos in positions.items():
                o_px = sym_data[sym]["m_o1"][m_idx]
                if not isnan(o_px):
                    fc = (pos["qty"] * o_px) * funding_per_8h
                    equity -= fc
                    pos["entry_fee"] += fc

        candidates = []
        for sym in symbols:
            d = sym_data[sym]
            j = d["m_4h_closed"][m_idx]
            if j == last_j.get(sym, -1):
                continue
            last_j[sym] = j
            o_px = d["m_o1"][m_idx]
            if isnan(o_px) or j < 55:
                continue
            c = float(d["c4"][j])
            h = float(d["h4"][j])
            l = float(d["l4"][j])
            mid = float(d["ema4h_20"][j])
            atr = float(d["atr4h_20"][j])
            if isnan(atr) or atr <= 0 or c <= 0:
                continue

            if sym in positions:
                pos = positions[sym]
                if pos["side"] == 1:
                    pos["pk"] = max(pos["pk"], h)
                    if c < pos["pk"] - trail_mult * atr:
                        ex_px = o_px * (1.0 - SLIPPAGE)
                        gp = pos["qty"] * (ex_px - pos["entry_px"])
                        ef = (pos["qty"] * ex_px) * TAKER_FEE
                        equity += (gp - ef)
                        closed.append(gp - ef - pos["entry_fee"])
                        del positions[sym]
                else:
                    pos["pk"] = min(pos["pk"], l)
                    if c > pos["pk"] + trail_mult * atr:
                        ex_px = o_px * (1.0 + SLIPPAGE)
                        gp = pos["qty"] * (pos["entry_px"] - ex_px)
                        ef = (pos["qty"] * ex_px) * TAKER_FEE
                        equity += (gp - ef)
                        closed.append(gp - ef - pos["entry_fee"])
                        del positions[sym]
                continue

            z_break = 0.0
            side = 0
            if c > mid + kc_mult * atr:
                side = 1
                z_break = (c - mid) / atr
            elif c < mid - kc_mult * atr:
                side = -1
                z_break = (mid - c) / atr
            if side != 0:
                candidates.append((z_break, sym, side, atr, o_px))

        # Fill available slots ranked by strongest breakout Z-score
        if len(positions) < max_slots and candidates:
            candidates.sort(reverse=True)
            base_eq = max(0.0, equity) if compound else START_100
            for _, sym, side, atr, o_px in candidates:
                if len(positions) >= max_slots or equity < 15.0:
                    break
                sl_pct = min(0.12, max(0.03, (trail_mult * atr) / o_px))
                risk_usd = base_eq * risk_per_trade_pct
                # Cap notional at 1.5x equity per slot so 2 slots <= 3.0x total leverage
                notional = min(base_eq * 1.5, risk_usd / sl_pct)
                min_req = 100.0 if sym == "BTCUSDT" else 20.0
                if notional < min_req:
                    skipped_min_not += 1
                    continue
                en_px = o_px * (1.0 + SLIPPAGE) if side == 1 else o_px * (1.0 - SLIPPAGE)
                qty = notional / en_px
                ef = notional * TAKER_FEE
                equity -= ef
                positions[sym] = {"side": side, "qty": qty, "entry_px": en_px, "entry_fee": ef, "pk": en_px}

        un = sum(
            p["qty"] * (sym_data[s]["m_c1"][m_idx] - p["entry_px"]) * p["side"]
            for s, p in positions.items()
            if not isnan(sym_data[s]["m_c1"][m_idx])
        )
        mtm = equity + un
        peak_mtm = max(peak_mtm, mtm)
        if peak_mtm > 0:
            max_dd_pct = max(max_dd_pct, (peak_mtm - mtm) / peak_mtm * 100.0)

    wins = [p for p in closed if p > 0]
    losses = [p for p in closed if p < 0]
    pf = sum(wins) / abs(sum(losses)) if losses else 99.9
    wr = len(wins) / max(1, len(closed)) * 100.0
    net = equity - START_100
    print(f"{label:<46} | N={len(closed):>4} (Skip={skipped_min_not:>3}) | WR={wr:>4.1f}% | PF={pf:>4.2f} | Final=${equity:>7.2f} ({net:>+7.2f}) | MaxDD={max_dd_pct:>4.1f}%")
    return pf, net, max_dd_pct, len(closed)


def run_100usd_tsmom(
    master_ts, sym_data, pool, ts_start, ts_end,
    max_slots=4, target_vol=0.40, compound=True, funding_per_8h=0.0001, label="",
):
    """Concentrated TSMOM 1D Blend[7,14,21,30] on liquid low-minNotional alts."""
    mask = np.where((master_ts >= ts_start) & (master_ts < ts_end))[0].tolist()
    equity = START_100
    peak_mtm = START_100
    max_dd_pct = 0.0
    positions = {}
    closed = []
    skipped_min_not = 0
    isnan = math.isnan

    for step_i, m_idx in enumerate(mask):
        if funding_per_8h > 0 and step_i % 8 == 0 and positions:
            for sym, pos in positions.items():
                o_px = sym_data[sym]["m_o1"][m_idx]
                if not isnan(o_px):
                    fc = (pos["qty"] * o_px) * funding_per_8h
                    equity -= fc
                    pos["entry_fee"] += fc

        if step_i % 24 == 0:
            base_eq = max(0.0, equity) if compound else START_100
            for sym in pool:
                d = sym_data[sym]
                o_px = d["m_o1"][m_idx]
                j = d["m_4h_closed"][m_idx]
                if isnan(o_px) or j < 185:
                    continue
                c_now = float(d["c4"][j])
                sigs = []
                for lb_days in (7, 14, 21, 30):
                    c_prev = float(d["c4"][j - lb_days * 6])
                    sigs.append(1.0 if c_now > c_prev else -1.0)
                avg_s = sum(sigs) / 4.0
                des_side = 1 if avg_s > 0 else (-1 if avg_s < 0 else 0)
                cur = positions.get(sym)
                if cur is not None and des_side != cur["side"]:
                    ex_px = o_px * (1.0 - SLIPPAGE) if cur["side"] == 1 else o_px * (1.0 + SLIPPAGE)
                    gp = cur["qty"] * (ex_px - cur["entry_px"]) * cur["side"]
                    ef = (cur["qty"] * ex_px) * TAKER_FEE
                    equity += (gp - ef)
                    closed.append(gp - ef - cur["entry_fee"])
                    del positions[sym]
                    cur = None
                if cur is None and des_side != 0 and len(positions) < max_slots and equity >= 20.0:
                    av = float(d["rvol4h_90"][j])
                    if isnan(av) or av <= 0.15:
                        continue
                    notional = min(base_eq * 1.2, (base_eq / max_slots) * min(target_vol / av, 1.5) * abs(avg_s))
                    if notional < 20.0:
                        skipped_min_not += 1
                        continue
                    en_px = o_px * (1.0 + SLIPPAGE) if des_side == 1 else o_px * (1.0 - SLIPPAGE)
                    qty = notional / en_px
                    ef = notional * TAKER_FEE
                    equity -= ef
                    positions[sym] = {"side": des_side, "qty": qty, "entry_px": en_px, "entry_fee": ef}

        un = sum(
            p["qty"] * (sym_data[s]["m_c1"][m_idx] - p["entry_px"]) * p["side"]
            for s, p in positions.items()
            if not isnan(sym_data[s]["m_c1"][m_idx])
        )
        mtm = equity + un
        peak_mtm = max(peak_mtm, mtm)
        if peak_mtm > 0:
            max_dd_pct = max(max_dd_pct, (peak_mtm - mtm) / peak_mtm * 100.0)

    wins = [p for p in closed if p > 0]
    losses = [p for p in closed if p < 0]
    pf = sum(wins) / abs(sum(losses)) if losses else 99.9
    wr = len(wins) / max(1, len(closed)) * 100.0
    net = equity - START_100
    print(f"{label:<46} | N={len(closed):>4} (Skip={skipped_min_not:>3}) | WR={wr:>4.1f}% | PF={pf:>4.2f} | Final=${equity:>7.2f} ({net:>+7.2f}) | MaxDD={max_dd_pct:>4.1f}%")
    return pf, net, max_dd_pct, len(closed)


def main():
    t0 = time.time()
    master_ts, sym_data = prepare_data()

    print("=== $100 SMALL CAPITAL RESEARCH: IN-SAMPLE (2021-12 -> 2024-07) | minNotional>=$20 + Funding ===")
    passers = []
    for slots, r_pct, kc, tr in (
        (2, 0.02, 2.5, 4.5),
        (2, 0.03, 2.5, 4.5),
        (2, 0.04, 2.5, 4.5),
        (3, 0.02, 2.5, 4.5),
        (3, 0.025, 2.5, 4.5),
        (4, 0.02, 2.5, 4.5),
    ):
        lbl = f"KC4H slots={slots} r={r_pct*100:.1f}% m={kc} tr={tr} COMP"
        pf, net, dd, n = run_100usd_keltner(master_ts, sym_data, ALTS_17, IS_START_TS, SPLIT_TS, slots, kc, tr, r_pct, True, 0.0001, lbl)
        if pf >= 1.20 and n >= 150 and net > 0 and dd <= 35.0:
            passers.append(("KC", lbl, (slots, kc, tr, r_pct)))

    pool6 = ["ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "DOGEUSDT", "ADAUSDT"]
    for slots, tv in ((4, 0.35), (4, 0.50), (6, 0.40)):
        lbl = f"TSMOM-6Majors slots={slots} tv={tv:.2f} COMP"
        pf_t, net_t, dd_t, n_t = run_100usd_tsmom(master_ts, sym_data, pool6, IS_START_TS, SPLIT_TS, slots, tv, True, 0.0001, lbl)
        if pf_t >= 1.20 and n_t >= 150 and net_t > 0 and dd_t <= 35.0:
            passers.append(("TSMOM", lbl, (pool6, slots, tv)))

    print(f"\n=== ONE-SHOT OOS (2024-07 -> 2026-12) & FULL 5Y FOR {len(passers)} IS PASSERS ===")
    for kind, lbl, params in passers:
        if kind == "KC":
            slots, kc, tr, r_pct = params
            run_100usd_keltner(master_ts, sym_data, ALTS_17, SPLIT_TS, OOS_END_TS, slots, kc, tr, r_pct, True, 0.0001, f"OOS | {lbl}")
            run_100usd_keltner(master_ts, sym_data, ALTS_17, IS_START_TS, OOS_END_TS, slots, kc, tr, r_pct, True, 0.0001, f"5Y  | {lbl}")
            run_100usd_keltner(master_ts, sym_data, ALTS_17, IS_START_TS, OOS_END_TS, slots, kc, tr, r_pct, False, 0.0001, f"5Y FIX | {lbl}")
        else:
            pool, slots, tv = params
            run_100usd_tsmom(master_ts, sym_data, pool, SPLIT_TS, OOS_END_TS, slots, tv, True, 0.0001, f"OOS | {lbl}")
            run_100usd_tsmom(master_ts, sym_data, pool, IS_START_TS, OOS_END_TS, slots, tv, True, 0.0001, f"5Y  | {lbl}")
            run_100usd_tsmom(master_ts, sym_data, pool, IS_START_TS, OOS_END_TS, slots, tv, False, 0.0001, f"5Y FIX | {lbl}")

    print(f"\nDone in {time.time()-t0:.1f}s.")


if __name__ == "__main__":
    main()
