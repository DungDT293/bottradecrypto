"""
Expanded Research & Backtest for $100 Capital on Binance USD-M Futures:
Goal: Test diverse strategy families to find the highest sustainable monthly return
without blowing up (MaxDD <= 55%, never liquidated, zero lookahead, real fees + funding).

Assumptions:
  - Start Capital: $100.00
  - Fees: 0.05% slippage + 0.05% taker fee per side (0.20% round-trip)
  - Funding: 0.03%/day (0.01% every 8h on open notional)
  - MinNotional: Tested under $5 (actual Binance minNotional for SOL/XRP/DOGE/ADA/AVAX/LINK/LTC/TRX/etc.)
    and $20 (conservative), skipping BTCUSDT ($100 min).
  - Strict IS (2021-12 -> 2024-07) -> ONE-SHOT OOS (2024-07 -> 2026-12) -> Full 5Y (~59.5 months).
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
LOW_MIN_ALTS = [
    s for s in ALTS_17
    if s not in ("ETHUSDT", "BNBUSDT")  # ETH/BNB are $20 minNotional; most other majors are $5-$10
]
START_100 = 100.0


def calc_cagr_monthly(final_eq, months):
    if final_eq <= 0 or months <= 0:
        return -100.0
    return ((final_eq / START_100) ** (1.0 / months) - 1.0) * 100.0


def enrich_indicators(sym_data):
    """Precompute Donchian, EMA50, BB20 on 4H closed bars (zero lookahead)."""
    for sym, d in sym_data.items():
        c4 = d["c4"]
        h4 = d["h4"]
        l4 = d["l4"]
        n = len(c4)
        # EMA50
        ema50 = np.full(n, np.nan)
        k = 2.0 / 51.0
        ema50[0] = c4[0]
        for i in range(1, n):
            ema50[i] = c4[i] * k + ema50[i - 1] * (1.0 - k)
        d["ema4h_50"] = ema50

        # Donchian 20 / 40 high & low (shifted by 1 so bar j compares against prior 20/40 bars)
        dc20_h = np.full(n, np.nan)
        dc20_l = np.full(n, np.nan)
        dc40_h = np.full(n, np.nan)
        dc40_l = np.full(n, np.nan)
        for i in range(20, n):
            dc20_h[i] = np.max(h4[i - 20 : i])
            dc20_l[i] = np.min(l4[i - 20 : i])
        for i in range(40, n):
            dc40_h[i] = np.max(h4[i - 40 : i])
            dc40_l[i] = np.min(l4[i - 40 : i])
        d["dc20_h"] = dc20_h
        d["dc20_l"] = dc20_l
        d["dc40_h"] = dc40_h
        d["dc40_l"] = dc40_l

        # BB20 mean & std on 4H close
        bb_mid = np.full(n, np.nan)
        bb_std = np.full(n, np.nan)
        for i in range(19, n):
            w = c4[i - 19 : i + 1]
            bb_mid[i] = np.mean(w)
            bb_std[i] = np.std(w)
        d["bb_mid"] = bb_mid
        d["bb_std"] = bb_std


def run_keltner_100(
    master_ts, sym_data, symbols, ts_start, ts_end,
    max_slots=2, kc_mult=2.5, trail_mult=4.5, risk_pct=0.04,
    max_slot_lev=2.0, min_notional=20.0, compound=True, funding_8h=0.0001,
):
    mask = np.where((master_ts >= ts_start) & (master_ts < ts_end))[0].tolist()
    months = len(mask) / (24.0 * 30.4375)
    equity = START_100
    peak_mtm = START_100
    max_dd = 0.0
    positions = {}
    closed = []
    last_j = {}
    skips = 0
    isnan = math.isnan

    for step_i, m_idx in enumerate(mask):
        if funding_8h > 0 and step_i % 8 == 0 and positions:
            for sym, pos in positions.items():
                o_px = sym_data[sym]["m_o1"][m_idx]
                if not isnan(o_px):
                    fc = (pos["qty"] * o_px) * funding_8h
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

            side = 0
            z = 0.0
            if c > mid + kc_mult * atr:
                side = 1
                z = (c - mid) / atr
            elif c < mid - kc_mult * atr:
                side = -1
                z = (mid - c) / atr
            if side != 0:
                candidates.append((z, sym, side, atr, o_px))

        if len(positions) < max_slots and candidates:
            candidates.sort(reverse=True)
            base_eq = max(0.0, equity) if compound else START_100
            for _, sym, side, atr, o_px in candidates:
                if len(positions) >= max_slots or equity < 10.0:
                    break
                sl_pct = min(0.12, max(0.03, (trail_mult * atr) / o_px))
                notional = min(base_eq * max_slot_lev, (base_eq * risk_pct) / sl_pct)
                min_req = 100.0 if sym == "BTCUSDT" else (20.0 if sym in ("ETHUSDT", "BNBUSDT") else min_notional)
                if notional < min_req:
                    skips += 1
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
            max_dd = max(max_dd, (peak_mtm - mtm) / peak_mtm * 100.0)
        if mtm <= 5.0:
            equity = 0.0
            break

    wins = [p for p in closed if p > 0]
    losses = [p for p in closed if p < 0]
    pf = sum(wins) / abs(sum(losses)) if losses else 99.9
    wr = len(wins) / max(1, len(closed)) * 100.0
    mo_pct = calc_cagr_monthly(equity, months)
    return {"n": len(closed), "skip": skips, "wr": wr, "pf": pf, "eq": equity, "dd": max_dd, "mo_pct": mo_pct}


def run_donchian_100(
    master_ts, sym_data, symbols, ts_start, ts_end,
    dc_len=20, trail_mult=4.5, max_slots=2, risk_pct=0.04,
    max_slot_lev=2.0, min_notional=5.0, trend_filter=False, compound=True, funding_8h=0.0001,
):
    mask = np.where((master_ts >= ts_start) & (master_ts < ts_end))[0].tolist()
    months = len(mask) / (24.0 * 30.4375)
    equity = START_100
    peak_mtm = START_100
    max_dd = 0.0
    positions = {}
    closed = []
    last_j = {}
    skips = 0
    isnan = math.isnan
    hk = f"dc{dc_len}_h"
    lk = f"dc{dc_len}_l"

    for step_i, m_idx in enumerate(mask):
        if funding_8h > 0 and step_i % 8 == 0 and positions:
            for sym, pos in positions.items():
                o_px = sym_data[sym]["m_o1"][m_idx]
                if not isnan(o_px):
                    fc = (pos["qty"] * o_px) * funding_8h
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
            dch = float(d[hk][j])
            dcl = float(d[lk][j])
            atr = float(d["atr4h_20"][j])
            ema50 = float(d["ema4h_50"][j])
            if isnan(dch) or isnan(atr) or atr <= 0:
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

            side = 0
            z = 0.0
            if c > dch and (not trend_filter or c > ema50):
                side = 1
                z = (c - dch) / atr
            elif c < dcl and (not trend_filter or c < ema50):
                side = -1
                z = (dcl - c) / atr
            if side != 0:
                candidates.append((z, sym, side, atr, o_px))

        if len(positions) < max_slots and candidates:
            candidates.sort(reverse=True)
            base_eq = max(0.0, equity) if compound else START_100
            for _, sym, side, atr, o_px in candidates:
                if len(positions) >= max_slots or equity < 10.0:
                    break
                sl_pct = min(0.12, max(0.03, (trail_mult * atr) / o_px))
                notional = min(base_eq * max_slot_lev, (base_eq * risk_pct) / sl_pct)
                min_req = 100.0 if sym == "BTCUSDT" else (20.0 if sym in ("ETHUSDT", "BNBUSDT") else min_notional)
                if notional < min_req:
                    skips += 1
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
            max_dd = max(max_dd, (peak_mtm - mtm) / peak_mtm * 100.0)
        if mtm <= 5.0:
            equity = 0.0
            break

    wins = [p for p in closed if p > 0]
    losses = [p for p in closed if p < 0]
    pf = sum(wins) / abs(sum(losses)) if losses else 99.9
    wr = len(wins) / max(1, len(closed)) * 100.0
    mo_pct = calc_cagr_monthly(equity, months)
    return {"n": len(closed), "skip": skips, "wr": wr, "pf": pf, "eq": equity, "dd": max_dd, "mo_pct": mo_pct}


def run_tsmom_100(
    master_ts, sym_data, pool, ts_start, ts_end,
    lookbacks=(7, 14, 21, 30), max_slots=4, target_vol=0.60, max_lev_cap=3.5,
    min_notional=5.0, compound=True, funding_8h=0.0001,
):
    mask = np.where((master_ts >= ts_start) & (master_ts < ts_end))[0].tolist()
    months = len(mask) / (24.0 * 30.4375)
    equity = START_100
    peak_mtm = START_100
    max_dd = 0.0
    positions = {}
    closed = []
    skips = 0
    isnan = math.isnan

    for step_i, m_idx in enumerate(mask):
        if funding_8h > 0 and step_i % 8 == 0 and positions:
            for sym, pos in positions.items():
                o_px = sym_data[sym]["m_o1"][m_idx]
                if not isnan(o_px):
                    fc = (pos["qty"] * o_px) * funding_8h
                    equity -= fc
                    pos["entry_fee"] += fc

        if step_i % 24 == 0 and equity >= 10.0:
            base_eq = max(0.0, equity) if compound else START_100
            for sym in pool:
                d = sym_data[sym]
                o_px = d["m_o1"][m_idx]
                j = d["m_4h_closed"][m_idx]
                if isnan(o_px) or j < max(lookbacks) * 6 + 5:
                    continue
                c_now = float(d["c4"][j])
                sigs = [1.0 if c_now > float(d["c4"][j - lb * 6]) else -1.0 for lb in lookbacks]
                avg_s = sum(sigs) / len(lookbacks)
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
                if cur is None and des_side != 0 and len(positions) < max_slots:
                    av = float(d["rvol4h_90"][j])
                    if isnan(av) or av <= 0.15:
                        continue
                    slot_budget = base_eq / max_slots
                    notional = min(base_eq * (max_lev_cap / max_slots), slot_budget * min(target_vol / av, 2.5) * abs(avg_s))
                    min_req = 20.0 if sym in ("ETHUSDT", "BNBUSDT") else min_notional
                    if notional < min_req:
                        skips += 1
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
            max_dd = max(max_dd, (peak_mtm - mtm) / peak_mtm * 100.0)
        if mtm <= 5.0:
            equity = 0.0
            break

    wins = [p for p in closed if p > 0]
    losses = [p for p in closed if p < 0]
    pf = sum(wins) / abs(sum(losses)) if losses else 99.9
    wr = len(wins) / max(1, len(closed)) * 100.0
    mo_pct = calc_cagr_monthly(equity, months)
    return {"n": len(closed), "skip": skips, "wr": wr, "pf": pf, "eq": equity, "dd": max_dd, "mo_pct": mo_pct}


def run_cs_momentum_100(
    master_ts, sym_data, pool, ts_start, ts_end,
    lb_days=14, top_k=2, rebal_hours=24, long_short=True, lev_total=1.5,
    min_notional=5.0, compound=True, funding_8h=0.0001,
):
    """Cross-Sectional Relative Strength: Long top_k strongest, Short bottom_k weakest (or Long-only)."""
    mask = np.where((master_ts >= ts_start) & (master_ts < ts_end))[0].tolist()
    months = len(mask) / (24.0 * 30.4375)
    equity = START_100
    peak_mtm = START_100
    max_dd = 0.0
    positions = {}
    closed = []
    skips = 0
    isnan = math.isnan

    for step_i, m_idx in enumerate(mask):
        if funding_8h > 0 and step_i % 8 == 0 and positions:
            for sym, pos in positions.items():
                o_px = sym_data[sym]["m_o1"][m_idx]
                if not isnan(o_px):
                    fc = (pos["qty"] * o_px) * funding_8h
                    equity -= fc
                    pos["entry_fee"] += fc

        if step_i % rebal_hours == 0 and equity >= 10.0:
            scores = []
            for sym in pool:
                d = sym_data[sym]
                j = d["m_4h_closed"][m_idx]
                o_px = d["m_o1"][m_idx]
                if isnan(o_px) or j < lb_days * 6 + 5:
                    continue
                c_now = float(d["c4"][j])
                c_prev = float(d["c4"][j - lb_days * 6])
                av = float(d["rvol4h_90"][j])
                if c_prev > 0 and not isnan(av) and av > 0.15:
                    ret = (c_now / c_prev - 1.0) / av
                    scores.append((ret, sym, o_px))
            scores.sort(reverse=True)
            desired = {}
            if len(scores) >= top_k * 2:
                for _, sym, _ in scores[:top_k]:
                    desired[sym] = 1
                if long_short:
                    for _, sym, _ in scores[-top_k:]:
                        desired[sym] = -1

            # Close positions no longer desired or flipped
            for sym in list(positions.keys()):
                if desired.get(sym, 0) != positions[sym]["side"]:
                    o_px = sym_data[sym]["m_o1"][m_idx]
                    if not isnan(o_px):
                        cur = positions[sym]
                        ex_px = o_px * (1.0 - SLIPPAGE) if cur["side"] == 1 else o_px * (1.0 + SLIPPAGE)
                        gp = cur["qty"] * (ex_px - cur["entry_px"]) * cur["side"]
                        ef = (cur["qty"] * ex_px) * TAKER_FEE
                        equity += (gp - ef)
                        closed.append(gp - ef - cur["entry_fee"])
                        del positions[sym]

            base_eq = max(0.0, equity) if compound else START_100
            n_slots = top_k * (2 if long_short else 1)
            notional = (base_eq * lev_total) / max(1, n_slots)
            for sym, des_side in desired.items():
                if sym in positions:
                    continue
                min_req = 20.0 if sym in ("ETHUSDT", "BNBUSDT") else min_notional
                if notional < min_req:
                    skips += 1
                    continue
                o_px = sym_data[sym]["m_o1"][m_idx]
                if isnan(o_px):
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
            max_dd = max(max_dd, (peak_mtm - mtm) / peak_mtm * 100.0)
        if mtm <= 5.0:
            equity = 0.0
            break

    wins = [p for p in closed if p > 0]
    losses = [p for p in closed if p < 0]
    pf = sum(wins) / abs(sum(losses)) if losses else 99.9
    wr = len(wins) / max(1, len(closed)) * 100.0
    mo_pct = calc_cagr_monthly(equity, months)
    return {"n": len(closed), "skip": skips, "wr": wr, "pf": pf, "eq": equity, "dd": max_dd, "mo_pct": mo_pct}


def run_bb_breakout_100(
    master_ts, sym_data, symbols, ts_start, ts_end,
    bb_mult=2.2, trail_mult=4.5, max_slots=2, risk_pct=0.04,
    max_slot_lev=2.0, min_notional=5.0, compound=True, funding_8h=0.0001,
):
    """4H Bollinger Band Breakout with EMA50 trend alignment & ATR trailing stop."""
    mask = np.where((master_ts >= ts_start) & (master_ts < ts_end))[0].tolist()
    months = len(mask) / (24.0 * 30.4375)
    equity = START_100
    peak_mtm = START_100
    max_dd = 0.0
    positions = {}
    closed = []
    last_j = {}
    skips = 0
    isnan = math.isnan

    for step_i, m_idx in enumerate(mask):
        if funding_8h > 0 and step_i % 8 == 0 and positions:
            for sym, pos in positions.items():
                o_px = sym_data[sym]["m_o1"][m_idx]
                if not isnan(o_px):
                    fc = (pos["qty"] * o_px) * funding_8h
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
            mid = float(d["bb_mid"][j])
            sd = float(d["bb_std"][j])
            atr = float(d["atr4h_20"][j])
            ema50 = float(d["ema4h_50"][j])
            if isnan(sd) or isnan(atr) or atr <= 0 or sd <= 0:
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

            side = 0
            z = 0.0
            if c > mid + bb_mult * sd and c > ema50:
                side = 1
                z = (c - mid) / sd
            elif c < mid - bb_mult * sd and c < ema50:
                side = -1
                z = (mid - c) / sd
            if side != 0:
                candidates.append((z, sym, side, atr, o_px))

        if len(positions) < max_slots and candidates:
            candidates.sort(reverse=True)
            base_eq = max(0.0, equity) if compound else START_100
            for _, sym, side, atr, o_px in candidates:
                if len(positions) >= max_slots or equity < 10.0:
                    break
                sl_pct = min(0.12, max(0.03, (trail_mult * atr) / o_px))
                notional = min(base_eq * max_slot_lev, (base_eq * risk_pct) / sl_pct)
                min_req = 20.0 if sym in ("ETHUSDT", "BNBUSDT") else min_notional
                if notional < min_req:
                    skips += 1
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
            max_dd = max(max_dd, (peak_mtm - mtm) / peak_mtm * 100.0)
        if mtm <= 5.0:
            equity = 0.0
            break

    wins = [p for p in closed if p > 0]
    losses = [p for p in closed if p < 0]
    pf = sum(wins) / abs(sum(losses)) if losses else 99.9
    wr = len(wins) / max(1, len(closed)) * 100.0
    mo_pct = calc_cagr_monthly(equity, months)
    return {"n": len(closed), "skip": skips, "wr": wr, "pf": pf, "eq": equity, "dd": max_dd, "mo_pct": mo_pct}


def fmt(lbl, r):
    return (
        f"{lbl:<48} | N={r['n']:>4} (Sk={r['skip']:>4}) | WR={r['wr']:>4.1f}% | "
        f"PF={r['pf']:>4.2f} | Eq=${r['eq']:>8.2f} | {r['mo_pct']:>+5.2f}%/mo | DD={r['dd']:>4.1f}%"
    )


def main():
    t0 = time.time()
    master_ts, sym_data = prepare_data()
    enrich_indicators(sym_data)

    tests = []

    # Family A: Keltner 4H ($5 minNotional low-min alts vs $20 alts)
    for slots, r_pct, kc, tr, lev, mn, pool, ptag in [
        (2, 0.03, 2.5, 4.5, 2.0, 20.0, ALTS_17, "A17-$20"),
        (2, 0.04, 2.5, 4.5, 2.0, 20.0, ALTS_17, "A17-$20"),
        (3, 0.03, 2.5, 4.5, 1.5, 5.0, LOW_MIN_ALTS, "Low15-$5"),
        (4, 0.025, 2.5, 4.5, 1.2, 5.0, LOW_MIN_ALTS, "Low15-$5"),
        (3, 0.03, 2.0, 4.5, 1.5, 5.0, LOW_MIN_ALTS, "Low15-$5"),
        (2, 0.05, 2.5, 5.0, 2.0, 5.0, LOW_MIN_ALTS, "Low15-$5"),
    ]:
        lbl = f"KC4H {ptag} s={slots} r={r_pct*100:.1f}% m={kc} tr={tr}"
        fn = lambda s, e, p=pool, sl=slots, kc_=kc, tr_=tr, rp=r_pct, lv=lev, mn_=mn: run_keltner_100(
            master_ts, sym_data, p, s, e, sl, kc_, tr_, rp, lv, mn_, True, 0.0001
        )
        tests.append((lbl, fn))

    # Family B: Donchian 4H Breakout
    for dc_l, tr, slots, r_pct, tf in [
        (20, 4.5, 3, 0.03, False),
        (20, 4.5, 3, 0.03, True),
        (40, 4.5, 2, 0.04, False),
        (40, 5.0, 3, 0.03, True),
    ]:
        lbl = f"DC{dc_l}-4H {'EMA50' if tf else 'Raw  '} s={slots} r={r_pct*100:.0f}% tr={tr}"
        fn = lambda s, e, dl=dc_l, tr_=tr, sl=slots, rp=r_pct, tf_=tf: run_donchian_100(
            master_ts, sym_data, LOW_MIN_ALTS, s, e, dl, tr_, sl, rp, 1.5, 5.0, tf_, True, 0.0001
        )
        tests.append((lbl, fn))

    # Family C: TSMOM 1D Concentrated on $5 minNotional alts
    pool8 = [s for s in LOW_MIN_ALTS if s in sym_data][:8]
    for lbs, slots, tv, cap in [
        ((7, 14, 21, 30), 4, 0.60, 3.0),
        ((7, 14, 21, 30), 6, 0.80, 3.5),
        ((7, 14, 21, 30), 8, 1.00, 4.0),
        ((3, 7, 14, 21), 6, 0.80, 3.5),
        ((5, 10, 20), 6, 0.90, 3.5),
    ]:
        lbl = f"TSMOM8 {lbs} s={slots} tv={tv:.1f} cap={cap:.1f}x"
        fn = lambda s, e, lb=lbs, sl=slots, tv_=tv, c=cap: run_tsmom_100(
            master_ts, sym_data, pool8, s, e, lb, sl, tv_, c, 5.0, True, 0.0001
        )
        tests.append((lbl, fn))

    # Family D: Cross-Sectional Momentum (Top-K)
    for lb, k, reb, ls, lev in [
        (7, 2, 24, True, 1.5),
        (14, 2, 24, True, 2.0),
        (7, 3, 24, True, 2.0),
        (14, 2, 24, False, 1.5),
    ]:
        lbl = f"CS-Mom lb={lb}d k={k} {'L/S' if ls else 'L-only'} lev={lev:.1f}x"
        fn = lambda s, e, lb_=lb, k_=k, rb=reb, ls_=ls, lv=lev: run_cs_momentum_100(
            master_ts, sym_data, LOW_MIN_ALTS, s, e, lb_, k_, rb, ls_, lv, 5.0, True, 0.0001
        )
        tests.append((lbl, fn))

    # Family E: Bollinger Band 4H Breakout + EMA50
    for bbm, tr, slots, r_pct in [
        (2.0, 4.5, 3, 0.03),
        (2.2, 4.5, 2, 0.04),
    ]:
        lbl = f"BB4H m={bbm} tr={tr} s={slots} r={r_pct*100:.0f}% +EMA50"
        fn = lambda s, e, bm=bbm, tr_=tr, sl=slots, rp=r_pct: run_bb_breakout_100(
            master_ts, sym_data, LOW_MIN_ALTS, s, e, bm, tr_, sl, rp, 1.5, 5.0, True, 0.0001
        )
        tests.append((lbl, fn))

    print("=== $100 EXPANDED IN-SAMPLE (2021-12 -> 2024-07) | Gate: PF>=1.15, Net>0, MaxDD<=55%, N>=80 ===")
    passers = []
    for lbl, fn in tests:
        r_is = fn(IS_START_TS, SPLIT_TS)
        ok = r_is["pf"] >= 1.15 and r_is["eq"] > START_100 and r_is["dd"] <= 55.0 and r_is["n"] >= 80
        mark = "PASS" if ok else "FAIL"
        print(f"[{mark}] {fmt(lbl, r_is)}")
        if ok:
            passers.append((lbl, fn, r_is))

    print(f"\n=== ONE-SHOT OOS (2024-07 -> 2026-12) & FULL 5Y FOR {len(passers)} IS PASSERS (Ranked by 5Y %/mo) ===")
    ranked = []
    for lbl, fn, r_is in passers:
        r_oos = fn(SPLIT_TS, OOS_END_TS)
        r_5y = fn(IS_START_TS, OOS_END_TS)
        ranked.append((r_5y["mo_pct"], lbl, r_is, r_oos, r_5y))

    ranked.sort(reverse=True, key=lambda x: x[0])
    for _, lbl, r_is, r_oos, r_5y in ranked:
        print(f"--- {lbl} ---")
        print("  " + fmt("IS  (21-12->24-07)", r_is))
        print("  " + fmt("OOS (24-07->26-12)", r_oos))
        print("  " + fmt("5Y  (21-12->26-12)", r_5y))

    print(f"\nDone in {time.time()-t0:.1f}s.")


if __name__ == "__main__":
    main()
