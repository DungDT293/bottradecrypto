import math
import sys
from pathlib import Path
import numpy as np

CUR_SCRATCH = Path(r"C:\Users\Admin\.gemini\antigravity\brain\b36a7952-7554-4de1-b206-08e4a3e6f1f3\scratch")
sys.path.insert(0, str(CUR_SCRATCH))
from subagent_intraday_breakout import prepare_data, IS_START_TS, OOS_END_TS, SYMBOLS_18, START_CAPITAL, SLIPPAGE, TAKER_FEE

master_ts, sym_data = prepare_data()
mask = np.where((master_ts >= IS_START_TS) & (master_ts < OOS_END_TS))[0].tolist()

for mode in ("4H_CLOSE_ONLY", "INTRABAR_1H_STOP"):
    equity = START_CAPITAL
    peak_mtm = START_CAPITAL
    max_dd = 0.0
    max_dd_pct = 0.0
    positions = {}
    closed = []
    last_j = {}
    for m_idx in mask:
        if mode == "INTRABAR_1H_STOP":
            for sym in list(positions.keys()):
                pos = positions[sym]
                cur1 = sym_data[sym]["m_1h_closed"][m_idx] + 1
                if cur1 < len(sym_data[sym]["h1"]):
                    hi1 = float(sym_data[sym]["h1"][cur1])
                    lo1 = float(sym_data[sym]["l1"][cur1])
                    side, sl = pos["side"], pos["sl"]
                    if (lo1 <= sl) if side == 1 else (hi1 >= sl):
                        ex_px = sl * (1.0 - SLIPPAGE) if side == 1 else sl * (1.0 + SLIPPAGE)
                        gp = pos["qty"] * (ex_px - pos["entry_px"]) * side
                        ef = (pos["qty"] * ex_px) * TAKER_FEE
                        equity += (gp - ef)
                        closed.append(gp - ef - pos["entry_fee"])
                        del positions[sym]
                        continue
                    if side == 1:
                        pos["pk"] = max(pos["pk"], hi1)
                        pos["sl"] = max(pos["sl"], pos["pk"] - 4.5 * pos["atr"])
                    else:
                        pos["pk"] = min(pos["pk"], lo1)
                        pos["sl"] = min(pos["sl"], pos["pk"] + 4.5 * pos["atr"])

        desired = {}
        tot_not = 0.0
        for sym in SYMBOLS_18:
            d = sym_data[sym]
            j = d["m_4h_closed"][m_idx]
            if j == last_j.get(sym, -1):
                continue
            last_j[sym] = j
            o_px = d["m_o1"][m_idx]
            if math.isnan(o_px) or j < 55:
                continue
            c = float(d["c4"][j])
            h = float(d["h4"][j])
            l = float(d["l4"][j])
            mid = float(d["ema4h_20"][j])
            atr = float(d["atr4h_20"][j])
            av = float(d["rvol4h_90"][j])
            if math.isnan(av) or av < 0.15 or math.isnan(atr) or atr <= 0:
                continue

            if mode == "4H_CLOSE_ONLY" and sym in positions:
                pos = positions[sym]
                if pos["side"] == 1:
                    pos["pk"] = max(pos["pk"], h)
                    if c < pos["pk"] - 4.5 * atr:
                        ex_px = o_px * (1.0 - SLIPPAGE)
                        gp = pos["qty"] * (ex_px - pos["entry_px"])
                        ef = (pos["qty"] * ex_px) * TAKER_FEE
                        equity += (gp - ef)
                        closed.append(gp - ef - pos["entry_fee"])
                        del positions[sym]
                else:
                    pos["pk"] = min(pos["pk"], l)
                    if c > pos["pk"] + 4.5 * atr:
                        ex_px = o_px * (1.0 + SLIPPAGE)
                        gp = pos["qty"] * (pos["entry_px"] - ex_px)
                        ef = (pos["qty"] * ex_px) * TAKER_FEE
                        equity += (gp - ef)
                        closed.append(gp - ef - pos["entry_fee"])
                        del positions[sym]
                continue

            if sym in positions:
                continue
            if c > mid + 2.5 * atr:
                side = 1
            elif c < mid - 2.5 * atr:
                side = -1
            else:
                continue
            w = min((0.60 / max(av, 0.25)) / 12.0, 0.25)
            desired[sym] = (side, START_CAPITAL * w, atr)
            tot_not += START_CAPITAL * w

        cur_not = sum(
            p["qty"] * sym_data[s]["m_o1"][m_idx]
            for s, p in positions.items()
            if not math.isnan(sym_data[s]["m_o1"][m_idx])
        )
        avail = max(0.0, START_CAPITAL * 1.25 - cur_not)
        sc = min(1.0, avail / tot_not) if tot_not > 0 else 1.0
        for sym, (side, rn, atr) in desired.items():
            dn = rn * sc
            if dn < 10.0:
                continue
            o_px = sym_data[sym]["m_o1"][m_idx]
            en_px = o_px * (1.0 + SLIPPAGE) if side == 1 else o_px * (1.0 - SLIPPAGE)
            qty = dn / en_px
            ef = dn * TAKER_FEE
            equity -= ef
            sl = en_px - 4.5 * atr if side == 1 else en_px + 4.5 * atr
            positions[sym] = {"side": side, "qty": qty, "entry_px": en_px, "entry_fee": ef, "pk": en_px, "sl": sl, "atr": atr}

        un = sum(
            p["qty"] * (sym_data[s]["m_c1"][m_idx] - p["entry_px"]) * p["side"]
            for s, p in positions.items()
            if not math.isnan(sym_data[s]["m_c1"][m_idx])
        )
        mtm = equity + un
        peak_mtm = max(peak_mtm, mtm)
        dd = peak_mtm - mtm
        if dd > max_dd:
            max_dd = dd
            max_dd_pct = max(max_dd_pct, dd / peak_mtm * 100.0)

    wins = [p for p in closed if p > 0]
    losses = [p for p in closed if p < 0]
    pf = sum(wins) / abs(sum(losses))
    print(f"{mode:<18} | N={len(closed)} | WR={len(wins)/len(closed)*100:.1f}% | PF={pf:.2f} | Net=${equity-START_CAPITAL:+.1f} | MaxDD=${max_dd:.1f} ({max_dd_pct:.1f}%)")
