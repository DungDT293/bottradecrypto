"""Extract exact daily & monthly breakdown for QUANTUM-D on $100 (2025-01 -> 2026-11)."""
import math
import pickle
import sys
from datetime import datetime, timezone
import numpy as np

sys.path.insert(0, r"d:\TOOL DUNG CODE\bottradecrypto\research\quant_audit_2026_12")
from research_100usd_hybrids_top100 import PKL_100, SLIPPAGE, TAKER_FEE, START_100, min_notional_for


def main():
    with open(PKL_100, "rb") as f:
        data = pickle.load(f)

    ts = data["timestamps"]
    symbols = data["symbols"]
    assets = data["assets"]
    ret7 = data["ret7_m"]
    ret14 = data["ret14_m"]
    btc_vol = data["btc_vol14"]
    btc_med = data["btc_vol_med180"]

    start_ms = int(datetime(2025, 1, 1, tzinfo=timezone.utc).timestamp() * 1000)
    end_ms = int(datetime(2026, 11, 27, tzinfo=timezone.utc).timestamp() * 1000)
    mask = np.where((ts >= start_ms) & (ts < end_ms))[0].tolist()

    equity = START_100
    positions = {}
    isnan = math.isnan
    daily_pnls = []
    monthly = {}
    day_start_eq = START_100
    cur_day = None
    cur_mo = None
    mo_start_eq = START_100
    mtm = START_100

    for step_i, i in enumerate(mask):
        dt = datetime.fromtimestamp(ts[i] / 1000, tz=timezone.utc)
        d_key = dt.strftime("%Y-%m-%d")
        m_key = dt.strftime("%Y-%m")
        if cur_day is None:
            cur_day = d_key
        if cur_mo is None:
            cur_mo = m_key

        for sym in list(positions.keys()):
            fr = float(assets[sym]["fr_event"][i])
            if not isnan(fr) and fr != 0.0:
                px = float(assets[sym]["open"][i])
                if not isnan(px):
                    equity -= (positions[sym]["qty"] * px) * fr * positions[sym]["side"]

        if step_i % 24 == 0 and equity >= 15.0:
            bv = float(btc_vol[i - 1]) if not isnan(btc_vol[i - 1]) else 0.5
            bm = float(btc_med[i - 1]) if not isnan(btc_med[i - 1]) else 0.5
            vol_scale = max(0.5, min(1.0, bm / bv)) if (bm > 0 and bv > bm) else 1.0
            desired = []
            for s_idx, sym in enumerate(symbols):
                a = assets[sym]
                if not a["active"][i - 1]:
                    continue
                o_px = float(a["open"][i])
                if isnan(o_px) or o_px <= 0:
                    continue
                r7, r14 = float(ret7[s_idx, i - 1]), float(ret14[s_idx, i - 1])
                c1d, e20, e50 = float(a["c_1d"][i - 1]), float(a["e20_1d"][i - 1]), float(a["e50_1d"][i - 1])
                er, frz = float(a["er_4h"][i - 1]), float(a["fr_z"][i - 1])
                if isnan(r7) or isnan(r14) or isnan(e50) or isnan(c1d):
                    continue
                sig = 1 if (r7 > 0 and r14 > 0 and c1d > e20 and e20 > e50) else (-1 if (r7 < 0 and r14 < 0 and c1d < e20 and e20 < e50) else 0)
                if sym in positions:
                    if sig != positions[sym]["side"]:
                        cur = positions[sym]
                        ex_px = o_px * (1.0 - SLIPPAGE) if cur["side"] == 1 else o_px * (1.0 + SLIPPAGE)
                        gp = cur["qty"] * (ex_px - cur["entry_px"]) * cur["side"]
                        ef = (cur["qty"] * ex_px) * TAKER_FEE
                        equity += (gp - ef)
                        del positions[sym]
                    else:
                        continue
                if sig != 0:
                    if not isnan(frz) and ((sig == 1 and frz > 2.2) or (sig == -1 and frz < -2.2)):
                        continue
                    desired.append(((abs(r7) + abs(r14)) * (er if not isnan(er) else 0.3), sym, sig, o_px))
            max_slots = 5 if equity < 120.0 else 10
            if len(positions) < max_slots and desired:
                desired.sort(reverse=True)
                for _, sym, sig, o_px in desired:
                    if len(positions) >= max_slots:
                        break
                    if sym in positions:
                        continue
                    notional = min(equity * (3.6 / max_slots), (equity / max_slots) * 0.9) * vol_scale
                    if notional < min_notional_for(sym):
                        continue
                    en_px = o_px * (1.0 + SLIPPAGE) if sig == 1 else o_px * (1.0 - SLIPPAGE)
                    qty = notional / en_px
                    ef = notional * TAKER_FEE
                    equity -= ef
                    positions[sym] = {"side": sig, "qty": qty, "entry_px": en_px}

        un = sum(
            p["qty"] * (float(assets[s]["close"][i]) - p["entry_px"]) * p["side"]
            for s, p in positions.items()
            if not isnan(float(assets[s]["close"][i]))
        )
        mtm = equity + un
        if d_key != cur_day:
            dp = mtm - day_start_eq
            daily_pnls.append((cur_day, dp, dp / day_start_eq * 100.0))
            day_start_eq = mtm
            cur_day = d_key
        if m_key != cur_mo:
            mp = mtm - mo_start_eq
            monthly[cur_mo] = (mp, mp / mo_start_eq * 100.0, mtm)
            mo_start_eq = mtm
            cur_mo = m_key

    mp = mtm - mo_start_eq
    monthly[cur_mo] = (mp, mp / mo_start_eq * 100.0, mtm)

    print("=== QUANTUM-D ($100 START) MONTHLY BREAKDOWN (2025-01 -> 2026-11) ===")
    for m, (usd, pct, eqm) in monthly.items():
        print(f"{m} | PnL={usd:+7.2f}$ ({pct:+6.2f}%) | EndEq=${eqm:6.2f}")
    dp_usd = np.array([x[1] for x in daily_pnls])
    dp_pct = np.array([x[2] for x in daily_pnls])
    print(f"\n=== DAILY STATS ({len(dp_usd)} days) ===")
    print(f"Win days: {(dp_usd>0).sum()}/{len(dp_usd)} ({(dp_usd>0).mean()*100:.1f}%)")
    print(f"Days >= +$3: {(dp_usd>=3).sum()} | Days >= +3%: {(dp_pct>=3).sum()} | Days >= +5%: {(dp_pct>=5).sum()}")
    print(f"Best day:  {dp_usd.max():+.2f}$ ({dp_pct.max():+.2f}%) | Worst day: {dp_usd.min():+.2f}$ ({dp_pct.min():+.2f}%)")
    print(f"Avg day:   {dp_usd.mean():+.2f}$ ({dp_pct.mean():+.2f}%) | Median: {np.median(dp_usd):+.2f}$")


if __name__ == "__main__":
    main()
