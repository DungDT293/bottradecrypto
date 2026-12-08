"""Check 2025-01 -> 2026-11 monthly & daily breakdown for TSMOM8 and KC4H on $100."""
import math
import sys
from datetime import datetime, timezone
import numpy as np

sys.path.insert(0, r"C:\Users\Admin\.gemini\antigravity\brain\b36a7952-7554-4de1-b206-08e4a3e6f1f3\scratch")
sys.path.insert(0, r"d:\TOOL DUNG CODE\bottradecrypto\research\quant_audit_2026_12")
from subagent_intraday_breakout import OOS_END_TS, SLIPPAGE, TAKER_FEE, prepare_data
from research_100usd_expanded import ALTS_17, START_100

S25_TS = int(datetime(2025, 1, 1, tzinfo=timezone.utc).timestamp() * 1000)


def report_tsmom8(master_ts, sym_data):
    pool = ["SOLUSDT", "XRPUSDT", "DOGEUSDT", "ADAUSDT", "AVAXUSDT", "LINKUSDT", "LTCUSDT", "NEARUSDT"]
    pool = [s for s in pool if s in sym_data]
    mask = np.where((master_ts >= S25_TS) & (master_ts < OOS_END_TS))[0].tolist()
    eq = START_100
    pos = {}
    daily = []
    monthly = {}
    d_eq = START_100
    m_eq = START_100
    cur_d = None
    cur_m = None
    mtm = START_100
    isnan = math.isnan

    for step_i, idx in enumerate(mask):
        dt = datetime.fromtimestamp(int(master_ts[idx]) / 1000.0, tz=timezone.utc)
        dk, mk = dt.strftime("%Y-%m-%d"), dt.strftime("%Y-%m")
        if cur_d is None:
            cur_d, cur_m = dk, mk

        if step_i % 8 == 0 and pos:
            for sym, p in pos.items():
                op = sym_data[sym]["m_o1"][idx]
                if not isnan(op):
                    eq -= (p["qty"] * op) * 0.0001

        if step_i % 24 == 0 and eq >= 10.0:
            for sym in pool:
                d = sym_data[sym]
                op = d["m_o1"][idx]
                j = d["m_4h_closed"][idx]
                if isnan(op) or j < 185:
                    continue
                cn = float(d["c4"][j])
                sigs = [1.0 if cn > float(d["c4"][j - lb * 6]) else -1.0 for lb in (7, 14, 21, 30)]
                avg_s = sum(sigs) / 4.0
                ds = 1 if avg_s > 0 else (-1 if avg_s < 0 else 0)
                cur = pos.get(sym)
                if cur is not None and ds != cur["side"]:
                    ex = op * (1.0 - SLIPPAGE) if cur["side"] == 1 else op * (1.0 + SLIPPAGE)
                    gp = cur["qty"] * (ex - cur["ep"]) * cur["side"]
                    ef = (cur["qty"] * ex) * TAKER_FEE
                    eq += (gp - ef)
                    del pos[sym]
                    cur = None
                if cur is None and ds != 0 and len(pos) < 6:
                    av = float(d["rvol4h_90"][j])
                    if isnan(av) or av <= 0.15:
                        continue
                    notional = min(eq * (3.5 / 6.0), (eq / 6.0) * min(0.80 / av, 2.5) * abs(avg_s))
                    if notional < 5.0:
                        continue
                    en = op * (1.0 + SLIPPAGE) if ds == 1 else op * (1.0 - SLIPPAGE)
                    qty = notional / en
                    ef = notional * TAKER_FEE
                    eq -= ef
                    pos[sym] = {"side": ds, "qty": qty, "ep": en}

        un = sum(p["qty"] * (sym_data[s]["m_c1"][idx] - p["ep"]) * p["side"] for s, p in pos.items() if not isnan(sym_data[s]["m_c1"][idx]))
        mtm = eq + un
        if dk != cur_d:
            daily.append((mtm - d_eq, (mtm - d_eq) / d_eq * 100.0))
            d_eq, cur_d = mtm, dk
        if mk != cur_m:
            monthly[cur_m] = (mtm - m_eq, (mtm - m_eq) / m_eq * 100.0, mtm)
            m_eq, cur_m = mtm, mk

    monthly[cur_m] = (mtm - m_eq, (mtm - m_eq) / m_eq * 100.0, mtm)
    print("\n=== TSMOM8 ($100 START, s=6, tv=0.8) MONTHLY (2025-01 -> 2026-12) ===")
    for m, (u, p, em) in monthly.items():
        print(f"{m} | PnL={u:+7.2f}$ ({p:+6.2f}%) | EndEq=${em:6.2f}")
    du = np.array([x[0] for x in daily])
    dp = np.array([x[1] for x in daily])
    print(f"DAILY ({len(du)}d): Win={(du>0).sum()}/{len(du)} ({(du>0).mean()*100:.1f}%) | >=+$3: {(du>=3).sum()} | Best: {du.max():+.2f}$ ({dp.max():+.2f}%) | Worst: {du.min():+.2f}$ ({dp.min():+.2f}%) | Avg: {du.mean():+.2f}$ ({dp.mean():+.2f}%)")


def report_kc4h(master_ts, sym_data):
    mask = np.where((master_ts >= S25_TS) & (master_ts < OOS_END_TS))[0].tolist()
    eq = START_100
    pos = {}
    last_j = {}
    daily = []
    monthly = {}
    d_eq = START_100
    m_eq = START_100
    cur_d = None
    cur_m = None
    mtm = START_100
    isnan = math.isnan

    for step_i, idx in enumerate(mask):
        dt = datetime.fromtimestamp(int(master_ts[idx]) / 1000.0, tz=timezone.utc)
        dk, mk = dt.strftime("%Y-%m-%d"), dt.strftime("%Y-%m")
        if cur_d is None:
            cur_d, cur_m = dk, mk

        if step_i % 8 == 0 and pos:
            for sym, p in pos.items():
                op = sym_data[sym]["m_o1"][idx]
                if not isnan(op):
                    eq -= (p["qty"] * op) * 0.0001

        cands = []
        for sym in ALTS_17:
            d = sym_data[sym]
            j = d["m_4h_closed"][idx]
            if j == last_j.get(sym, -1):
                continue
            last_j[sym] = j
            op = d["m_o1"][idx]
            if isnan(op) or j < 55:
                continue
            c, h, l = float(d["c4"][j]), float(d["h4"][j]), float(d["l4"][j])
            mid, atr = float(d["ema4h_20"][j]), float(d["atr4h_20"][j])
            if isnan(atr) or atr <= 0:
                continue
            if sym in pos:
                p = pos[sym]
                if p["side"] == 1:
                    p["pk"] = max(p["pk"], h)
                    if c < p["pk"] - 4.5 * atr:
                        ex = op * (1.0 - SLIPPAGE)
                        eq += p["qty"] * (ex - p["ep"]) - (p["qty"] * ex) * TAKER_FEE
                        del pos[sym]
                else:
                    p["pk"] = min(p["pk"], l)
                    if c > p["pk"] + 4.5 * atr:
                        ex = op * (1.0 + SLIPPAGE)
                        eq += p["qty"] * (p["ep"] - ex) - (p["qty"] * ex) * TAKER_FEE
                        del pos[sym]
                continue
            if c > mid + 2.5 * atr:
                cands.append(((c - mid) / atr, sym, 1, atr, op))
            elif c < mid - 2.5 * atr:
                cands.append(((mid - c) / atr, sym, -1, atr, op))

        if len(pos) < 2 and cands and eq >= 15.0:
            cands.sort(reverse=True)
            for _, sym, side, atr, op in cands:
                if len(pos) >= 2:
                    break
                sl_pct = min(0.12, max(0.03, (4.5 * atr) / op))
                notional = min(eq * 2.0, (eq * 0.03) / sl_pct)
                min_req = 20.0 if sym in ("ETHUSDT", "BNBUSDT") else 5.0
                if notional < min_req:
                    continue
                en = op * (1.0 + SLIPPAGE) if side == 1 else op * (1.0 - SLIPPAGE)
                qty = notional / en
                eq -= notional * TAKER_FEE
                pos[sym] = {"side": side, "qty": qty, "ep": en, "pk": en}

        un = sum(p["qty"] * (sym_data[s]["m_c1"][idx] - p["ep"]) * p["side"] for s, p in pos.items() if not isnan(sym_data[s]["m_c1"][idx]))
        mtm = eq + un
        if dk != cur_d:
            daily.append((mtm - d_eq, (mtm - d_eq) / d_eq * 100.0))
            d_eq, cur_d = mtm, dk
        if mk != cur_m:
            monthly[cur_m] = (mtm - m_eq, (mtm - m_eq) / m_eq * 100.0, mtm)
            m_eq, cur_m = mtm, mk

    monthly[cur_m] = (mtm - m_eq, (mtm - m_eq) / m_eq * 100.0, mtm)
    print("\n=== KC4H ($100 START, s=2, r=3%) MONTHLY (2025-01 -> 2026-12) ===")
    for m, (u, p, em) in monthly.items():
        print(f"{m} | PnL={u:+7.2f}$ ({p:+6.2f}%) | EndEq=${em:6.2f}")
    du = np.array([x[0] for x in daily])
    dp = np.array([x[1] for x in daily])
    print(f"DAILY ({len(du)}d): Win={(du>0).sum()}/{len(du)} ({(du>0).mean()*100:.1f}%) | >=+$3: {(du>=3).sum()} | Best: {du.max():+.2f}$ ({dp.max():+.2f}%) | Worst: {du.min():+.2f}$ ({dp.min():+.2f}%) | Avg: {du.mean():+.2f}$ ({dp.mean():+.2f}%)")


def main():
    ts, sd = prepare_data()
    report_tsmom8(ts, sd)
    report_kc4h(ts, sd)


if __name__ == "__main__":
    main()
