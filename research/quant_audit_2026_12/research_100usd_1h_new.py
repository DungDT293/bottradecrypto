"""
New 1H Strategy Families for $100 Capital (5Y 1H Data, Zero Lookahead, 0.20% RT + 0.03%/day Funding):
  1. 1H Volatility Compression + 24H Breakout (1H-VolComp-BO)
  2. 1H Statistical Arbitrage Pairs Mean-Reversion (1H-StatArb, alt-vs-alt)
  3. 1H Trend (EMA50/200) + RSI(2) Pullback (1H-RSI2)
Reports %/day, %/month, PF, WR, MaxDD%, Final $.
"""

import math
import sys
import time
from pathlib import Path

import numpy as np

CUR_SCRATCH = Path(r"C:\Users\Admin\.gemini\antigravity\brain\b36a7952-7554-4de1-b206-08e4a3e6f1f3\scratch")
sys.path.insert(0, str(CUR_SCRATCH))
sys.path.insert(0, r"d:\TOOL DUNG CODE\bottradecrypto\research\quant_audit_2026_12")

from subagent_intraday_breakout import IS_START_TS, OOS_END_TS, SLIPPAGE, SPLIT_TS, SYMBOLS_18, TAKER_FEE, prepare_data
from research_100usd_expanded import LOW_MIN_ALTS, START_100, calc_cagr_monthly


def calc_daily_pct(final_eq, days):
    if final_eq <= 0 or days <= 0:
        return -100.0
    return ((final_eq / START_100) ** (1.0 / days) - 1.0) * 100.0


def enrich_1h(sym_data):
    for sym, d in sym_data.items():
        atr = d["atr1h_14"]
        c1 = d["c1"]
        n = len(c1)
        atr_sma50 = np.full(n, np.nan)
        for i in range(50, n):
            atr_sma50[i] = np.nanmean(atr[i - 49 : i + 1])
        d["atr1h_sma50"] = atr_sma50

        # RSI(2) on 1H close
        rsi2 = np.full(n, np.nan)
        diffs = np.diff(c1, prepend=c1[0])
        gains = np.maximum(diffs, 0.0)
        losses = np.maximum(-diffs, 0.0)
        avg_g = 0.0
        avg_l = 0.0
        for i in range(1, n):
            avg_g = (avg_g * 1.0 + gains[i]) / 2.0
            avg_l = (avg_l * 1.0 + losses[i]) / 2.0
            if i >= 5:
                rs = avg_g / avg_l if avg_l > 1e-12 else 999.0
                rsi2[i] = 100.0 - (100.0 / (1.0 + rs))
        d["rsi2_1h"] = rsi2


def run_1h_volcomp_bo(
    master_ts, sym_data, symbols, ts_start, ts_end,
    max_slots=3, risk_pct=0.03, sl_atr=2.0, tp_atr=4.0, stale_h=16,
    vol_mult=1.2, max_slot_lev=2.0, min_notional=5.0, funding_8h=0.0001,
):
    mask = np.where((master_ts >= ts_start) & (master_ts < ts_end))[0].tolist()
    days = len(mask) / 24.0
    months = days / 30.4375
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

        candidates = []
        for sym in symbols:
            d = sym_data[sym]
            k = d["m_1h_closed"][m_idx]
            o_px = d["m_o1"][m_idx]
            if isnan(o_px) or k < 60:
                continue
            c = float(d["c1"][k])
            h = float(d["h1"][k])
            l = float(d["l1"][k])
            atr = float(d["atr1h_14"][k])
            atr_ma = float(d["atr1h_sma50"][k])
            hi24 = float(d["hi1h_24"][k])
            lo24 = float(d["lo1h_24"][k])
            v = float(d["v1"][k])
            vma = float(d["vol1h_ma20"][k])
            if isnan(atr) or isnan(atr_ma) or isnan(hi24) or atr <= 0:
                continue

            if sym in positions:
                pos = positions[sym]
                pos["age"] += 1
                hit = False
                if pos["side"] == 1:
                    if l <= pos["sl"] or h >= pos["tp"] or pos["age"] >= stale_h:
                        hit = True
                else:
                    if h >= pos["sl"] or l <= pos["tp"] or pos["age"] >= stale_h:
                        hit = True
                if hit:
                    # Conservative intrabar fill at SL if SL touched, else TP or open
                    if pos["side"] == 1:
                        ex_raw = pos["sl"] if l <= pos["sl"] else (pos["tp"] if h >= pos["tp"] else o_px)
                        ex_px = ex_raw * (1.0 - SLIPPAGE)
                    else:
                        ex_raw = pos["sl"] if h >= pos["sl"] else (pos["tp"] if l <= pos["tp"] else o_px)
                        ex_px = ex_raw * (1.0 + SLIPPAGE)
                    gp = pos["qty"] * (ex_px - pos["entry_px"]) * pos["side"]
                    ef = (pos["qty"] * ex_px) * TAKER_FEE
                    equity += (gp - ef)
                    closed.append(gp - ef - pos["entry_fee"])
                    del positions[sym]
                continue

            if atr < atr_ma and v > vma * vol_mult:
                hi_prev = float(d["hi1h_24"][k - 1])
                lo_prev = float(d["lo1h_24"][k - 1])
                if c > hi_prev:
                    candidates.append(((c - hi_prev) / atr, sym, 1, atr, o_px))
                elif c < lo_prev:
                    candidates.append(((lo_prev - c) / atr, sym, -1, atr, o_px))

        if len(positions) < max_slots and candidates and equity >= 10.0:
            candidates.sort(reverse=True)
            for _, sym, side, atr, o_px in candidates:
                if len(positions) >= max_slots:
                    break
                sl_dist = sl_atr * atr
                sl_pct = min(0.08, max(0.008, sl_dist / o_px))
                notional = min(equity * max_slot_lev, (equity * risk_pct) / sl_pct)
                min_req = 20.0 if sym in ("ETHUSDT", "BNBUSDT") else min_notional
                if notional < min_req:
                    skips += 1
                    continue
                en_px = o_px * (1.0 + SLIPPAGE) if side == 1 else o_px * (1.0 - SLIPPAGE)
                qty = notional / en_px
                ef = notional * TAKER_FEE
                equity -= ef
                sl_px = en_px - sl_dist if side == 1 else en_px + sl_dist
                tp_px = en_px + tp_atr * atr if side == 1 else en_px - tp_atr * atr
                positions[sym] = {"side": side, "qty": qty, "entry_px": en_px, "entry_fee": ef, "sl": sl_px, "tp": tp_px, "age": 0}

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
    return {"n": len(closed), "skip": skips, "wr": wr, "pf": pf, "eq": equity, "dd": max_dd, "mo": calc_cagr_monthly(equity, months), "day": calc_daily_pct(equity, days)}


def run_1h_rsi2(
    master_ts, sym_data, symbols, ts_start, ts_end,
    max_slots=3, risk_pct=0.03, sl_atr=2.0, tp_atr=2.5, rsi_lo=10.0, rsi_hi=90.0,
    max_slot_lev=2.0, min_notional=5.0, funding_8h=0.0001,
):
    """1H EMA50/200 Trend + RSI(2) Extreme Pullback."""
    mask = np.where((master_ts >= ts_start) & (master_ts < ts_end))[0].tolist()
    days = len(mask) / 24.0
    months = days / 30.4375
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

        candidates = []
        for sym in symbols:
            d = sym_data[sym]
            k = d["m_1h_closed"][m_idx]
            o_px = d["m_o1"][m_idx]
            if isnan(o_px) or k < 205:
                continue
            c = float(d["c1"][k])
            h = float(d["h1"][k])
            l = float(d["l1"][k])
            ema20 = float(d["ema1h_20"][k])
            ema50 = float(d["ema1h_50"][k])
            ema200 = float(d["ema1h_200"][k])
            atr = float(d["atr1h_14"][k])
            rsi = float(d["rsi2_1h"][k])
            if isnan(rsi) or isnan(atr) or atr <= 0:
                continue

            if sym in positions:
                pos = positions[sym]
                hit_sl = (l <= pos["sl"]) if pos["side"] == 1 else (h >= pos["sl"])
                hit_tp = (h >= pos["tp"]) if pos["side"] == 1 else (l <= pos["tp"])
                rev_exit = (c > ema20) if pos["side"] == 1 else (c < ema20)
                if hit_sl or hit_tp or rev_exit:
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

            if c > ema200 and ema50 > ema200 and rsi < rsi_lo:
                candidates.append((rsi_lo - rsi, sym, 1, atr, o_px))
            elif c < ema200 and ema50 < ema200 and rsi > rsi_hi:
                candidates.append((rsi - rsi_hi, sym, -1, atr, o_px))

        if len(positions) < max_slots and candidates and equity >= 10.0:
            candidates.sort(reverse=True)
            for _, sym, side, atr, o_px in candidates:
                if len(positions) >= max_slots:
                    break
                sl_dist = sl_atr * atr
                sl_pct = min(0.08, max(0.008, sl_dist / o_px))
                notional = min(equity * max_slot_lev, (equity * risk_pct) / sl_pct)
                min_req = 20.0 if sym in ("ETHUSDT", "BNBUSDT") else min_notional
                if notional < min_req:
                    skips += 1
                    continue
                en_px = o_px * (1.0 + SLIPPAGE) if side == 1 else o_px * (1.0 - SLIPPAGE)
                qty = notional / en_px
                ef = notional * TAKER_FEE
                equity -= ef
                sl_px = en_px - sl_dist if side == 1 else en_px + sl_dist
                tp_px = en_px + tp_atr * atr if side == 1 else en_px - tp_atr * atr
                positions[sym] = {"side": side, "qty": qty, "entry_px": en_px, "entry_fee": ef, "sl": sl_px, "tp": tp_px}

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
    return {"n": len(closed), "skip": skips, "wr": wr, "pf": pf, "eq": equity, "dd": max_dd, "mo": calc_cagr_monthly(equity, months), "day": calc_daily_pct(equity, days)}


def run_1h_statarb(
    master_ts, sym_data, pairs, ts_start, ts_end,
    beta_win=720, z_win=168, z_entry=2.2, z_exit=0.3, z_stop=4.0,
    max_pair_slots=2, lev_per_leg=0.8, funding_8h=0.0001,
):
    """1H Statistical Arbitrage Pairs Trading (Alt-vs-Alt, zero lookahead OLS beta)."""
    mask = np.where((master_ts >= ts_start) & (master_ts < ts_end))[0].tolist()
    days = len(mask) / 24.0
    months = days / 30.4375
    equity = START_100
    peak_mtm = START_100
    max_dd = 0.0
    positions = {}  # pair_key -> dict
    closed = []
    skips = 0
    isnan = math.isnan

    for step_i, m_idx in enumerate(mask):
        if funding_8h > 0 and step_i % 8 == 0 and positions:
            for pk, pos in positions.items():
                s1, s2 = pk
                o1 = sym_data[s1]["m_o1"][m_idx]
                o2 = sym_data[s2]["m_o1"][m_idx]
                if not isnan(o1) and not isnan(o2):
                    fc = (pos["q1"] * o1 + pos["q2"] * o2) * funding_8h
                    equity -= fc
                    pos["fees"] += fc

        for s1, s2 in pairs:
            pk = (s1, s2)
            d1, d2 = sym_data[s1], sym_data[s2]
            k1, k2 = d1["m_1h_closed"][m_idx], d2["m_1h_closed"][m_idx]
            o1, o2 = d1["m_o1"][m_idx], d2["m_o1"][m_idx]
            if isnan(o1) or isnan(o2) or k1 < beta_win + 5 or k2 < beta_win + 5:
                continue
            y = np.log(d1["c1"][k1 - beta_win + 1 : k1 + 1])
            x = np.log(d2["c1"][k2 - beta_win + 1 : k2 + 1])
            vx = np.var(x)
            if vx <= 1e-12:
                continue
            beta = np.cov(x, y, ddof=0)[0, 1] / vx
            if beta <= 0.2 or beta >= 3.0:
                continue
            spread = y - beta * x
            recent = spread[-z_win:]
            sd = np.std(recent)
            if sd <= 1e-9:
                continue
            z = (spread[-1] - np.mean(recent)) / sd

            if pk in positions:
                pos = positions[pk]
                # Exit if mean reverted or stop-loss blowout
                exit_mr = (pos["dir"] == 1 and z >= -z_exit) or (pos["dir"] == -1 and z <= z_exit)
                exit_sl = abs(z) >= z_stop
                if exit_mr or exit_sl:
                    ex1 = o1 * (1.0 - SLIPPAGE) if pos["dir"] == 1 else o1 * (1.0 + SLIPPAGE)
                    ex2 = o2 * (1.0 + SLIPPAGE) if pos["dir"] == 1 else o2 * (1.0 - SLIPPAGE)
                    pnl1 = pos["q1"] * (ex1 - pos["p1"]) * pos["dir"]
                    pnl2 = pos["q2"] * (ex2 - pos["p2"]) * (-pos["dir"])
                    ef = (pos["q1"] * ex1 + pos["q2"] * ex2) * TAKER_FEE
                    net_p = pnl1 + pnl2 - ef - pos["fees"]
                    equity += (pnl1 + pnl2 - ef)
                    closed.append(net_p)
                    del positions[pk]
                continue

            if len(positions) < max_pair_slots and abs(z) >= z_entry and equity >= 15.0:
                d_dir = 1 if z < -z_entry else -1  # dir=1: Long s1, Short s2
                n1 = equity * lev_per_leg
                n2 = n1
                if n1 < 10.0 or n2 < 10.0:
                    skips += 1
                    continue
                p1 = o1 * (1.0 + SLIPPAGE) if d_dir == 1 else o1 * (1.0 - SLIPPAGE)
                p2 = o2 * (1.0 - SLIPPAGE) if d_dir == 1 else o2 * (1.0 + SLIPPAGE)
                q1 = n1 / p1
                q2 = n2 / p2
                ef = (n1 + n2) * TAKER_FEE
                equity -= ef
                positions[pk] = {"dir": d_dir, "q1": q1, "q2": q2, "p1": p1, "p2": p2, "fees": ef}

        un = 0.0
        for (s1, s2), pos in positions.items():
            c1, c2 = sym_data[s1]["m_c1"][m_idx], sym_data[s2]["m_c1"][m_idx]
            if not isnan(c1) and not isnan(c2):
                un += pos["q1"] * (c1 - pos["p1"]) * pos["dir"] + pos["q2"] * (c2 - pos["p2"]) * (-pos["dir"])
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
    return {"n": len(closed), "skip": skips, "wr": wr, "pf": pf, "eq": equity, "dd": max_dd, "mo": calc_cagr_monthly(equity, months), "day": calc_daily_pct(equity, days)}


def fmt1h(lbl, r):
    return f"{lbl:<44} | N={r['n']:>4} | WR={r['wr']:>4.1f}% | PF={r['pf']:>4.2f} | Eq=${r['eq']:>7.2f} | {r['day']:>+5.2f}%/d | {r['mo']:>+5.2f}%/mo | DD={r['dd']:>4.1f}%"


def main():
    t0 = time.time()
    master_ts, sym_data = prepare_data()
    enrich_1h(sym_data)

    tests = []
    # 1. 1H Vol-Compression Breakout
    for sl_a, tp_a, st, rp in [(2.0, 4.0, 16, 0.03), (1.5, 3.5, 12, 0.03), (2.0, 5.0, 24, 0.04)]:
        lbl = f"1H-VolCompBO sl={sl_a} tp={tp_a} st={st}h r={rp*100:.0f}%"
        fn = lambda s, e, sl=sl_a, tp=tp_a, st_=st, r=rp: run_1h_volcomp_bo(master_ts, sym_data, LOW_MIN_ALTS, s, e, 3, r, sl, tp, st_, 1.2, 2.0, 5.0, 0.0001)
        tests.append((lbl, fn))

    # 2. 1H Trend + RSI(2) Pullback
    for sl_a, tp_a, rlo, rp in [(2.0, 2.5, 10.0, 0.03), (1.5, 3.0, 5.0, 0.03), (2.5, 3.5, 10.0, 0.04)]:
        lbl = f"1H-RSI2 sl={sl_a} tp={tp_a} rsi<{rlo:.0f} r={rp*100:.0f}%"
        fn = lambda s, e, sl=sl_a, tp=tp_a, rl=rlo, r=rp: run_1h_rsi2(master_ts, sym_data, LOW_MIN_ALTS, s, e, 3, r, sl, tp, rl, 100.0 - rl, 2.0, 5.0, 0.0001)
        tests.append((lbl, fn))

    # 3. 1H StatArb Pairs (Alt-Alt)
    pairs = [("SOLUSDT", "AVAXUSDT"), ("XRPUSDT", "ADAUSDT"), ("LINKUSDT", "DOTUSDT"), ("DOGEUSDT", "ADAUSDT")]
    pairs = [(a, b) for a, b in pairs if a in sym_data and b in sym_data]
    for zw, ze, lev in [(168, 2.2, 0.8), (168, 2.5, 1.0), (336, 2.2, 0.8)]:
        lbl = f"1H-StatArb z={zw}h ent={ze} lev={lev:.1f}x"
        fn = lambda s, e, z1=zw, z2=ze, lv=lev: run_1h_statarb(master_ts, sym_data, pairs, s, e, 720, z1, z2, 0.3, 4.0, 2, lv, 0.0001)
        tests.append((lbl, fn))

    print("=== $100 NEW 1H STRATEGIES: IN-SAMPLE (2021-12 -> 2024-07) ===")
    passers = []
    for lbl, fn in tests:
        r_is = fn(IS_START_TS, SPLIT_TS)
        ok = r_is["pf"] >= 1.15 and r_is["eq"] > START_100 and r_is["dd"] <= 55.0 and r_is["n"] >= 60
        print(f"[{'PASS' if ok else 'FAIL'}] {fmt1h(lbl, r_is)}")
        if ok:
            passers.append((lbl, fn, r_is))

    print(f"\n=== OOS & 5Y FOR {len(passers)} PASSERS ===")
    for lbl, fn, r_is in passers:
        r_oos = fn(SPLIT_TS, OOS_END_TS)
        r_5y = fn(IS_START_TS, OOS_END_TS)
        print(f"--- {lbl} ---")
        print("  " + fmt1h("IS  (21-12->24-07)", r_is))
        print("  " + fmt1h("OOS (24-07->26-12)", r_oos))
        print("  " + fmt1h("5Y  (21-12->26-12)", r_5y))

    print(f"\nDone in {time.time()-t0:.1f}s.")


if __name__ == "__main__":
    main()
