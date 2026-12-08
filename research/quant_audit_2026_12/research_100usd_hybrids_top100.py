"""
Creative Multi-Factor & Hybrid Strategies for $100 Capital on Top-100 Binance Futures (5Y 1H Data):
Uses precomp_top100_5y.pkl (100 coins, 44,429 1H bars, real historical funding fr_event,
fr_z, er_4h Efficiency Ratio, TTM Squeeze sqz_fire, bull_sweep/bear_sweep, bull_div/bear_div,
bull_breadth/bear_breadth, e20_1d, e50_1d, don20_hi/lo).

Tests 5 genuinely new hybrid combinations:
  1. Top-100 Selective TSMOM + Anti-Crowding Funding Shield (fr_z) + Efficiency Ratio (er_4h)
  2. Market-Breadth Regime Switch + TTM Squeeze Fire 4H + Maker Limit Pullback (real fill check)
  3. Top-100 Extreme Funding (fr_z) + Liquidity Sweep / Divergence Contrarian
  4. Top-100 Donchian20 4H + 1D EMA20/50 + Breadth + Maker Limit Entry
  5. Dual-Engine $100 Blend (50% Top-100 Selective TSMOM + 50% Squeeze/Donchian Maker)
Zero lookahead, real minNotional ($5 alts / $20 ETH-BNB / $100 BTC), real 8h funding fr_event.
"""

import math
import pickle
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

PKL_100 = Path(r"C:\Users\Admin\.gemini\antigravity\brain\892fef53-13ba-4f16-b79f-a9e279f40774\scratch\precomp_top100_5y.pkl")
IS_START_MS = int(datetime(2021, 12, 1, tzinfo=timezone.utc).timestamp() * 1000)
SPLIT_MS = int(datetime(2024, 7, 1, tzinfo=timezone.utc).timestamp() * 1000)
OOS_END_MS = int(datetime(2026, 11, 27, tzinfo=timezone.utc).timestamp() * 1000)

SLIPPAGE = 0.0005
TAKER_FEE = 0.0005
MAKER_FEE = 0.0002
START_100 = 100.0


def min_notional_for(sym):
    if sym == "BTCUSDT":
        return 100.0
    if sym in ("ETHUSDT", "BNBUSDT"):
        return 20.0
    return 5.0


def run_top100_selective_tsmom(
    data, ts_start, ts_end,
    max_slots=10, target_vol=1.0, max_lev_cap=4.0, er_min=0.0, fr_z_max=2.5,
    use_breadth_tilt=False,
):
    """
    Scan all 100 coins every 24h; rank by |ret7+ret14| momentum * er_4h;
    block crowded entries (fr_z > fr_z_max for longs, < -fr_z_max for shorts).
    """
    ts = data["timestamps"]
    symbols = data["symbols"]
    assets = data["assets"]
    ret7 = data["ret7_m"]
    ret14 = data["ret14_m"]
    bull_b = data["bull_breadth"]
    bear_b = data["bear_breadth"]

    mask = np.where((ts >= ts_start) & (ts < ts_end))[0].tolist()
    days = len(mask) / 24.0
    months = days / 30.4375
    equity = START_100
    peak_mtm = START_100
    max_dd = 0.0
    positions = {}
    closed = []
    skips = 0
    isnan = math.isnan

    for step_i, i in enumerate(mask):
        if i < 200:
            continue
        # Real historical funding every 8h
        for sym in list(positions.keys()):
            a = assets[sym]
            fr = float(a["fr_event"][i])
            if not isnan(fr) and fr != 0.0:
                px = float(a["open"][i])
                if not isnan(px):
                    pos = positions[sym]
                    # Long pays positive funding; Short receives positive funding
                    fc = (pos["qty"] * px) * fr * pos["side"]
                    equity -= fc
                    pos["fees"] += fc

        if step_i % 24 == 0 and equity >= 15.0:
            # Close positions whose trend flipped or weakened
            desired = []
            bb = float(bull_b[i - 1]) if not isnan(bull_b[i - 1]) else 0.5
            brb = float(bear_b[i - 1]) if not isnan(bear_b[i - 1]) else 0.5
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
                    if not use_breadth_tilt or bb >= 0.35:
                        sig = 1
                elif r7 < 0 and r14 < 0 and c1d < e20 and e20 < e50:
                    if not use_breadth_tilt or brb >= 0.35:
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
                    if not isnan(er) and er < er_min:
                        continue
                    if not isnan(frz):
                        if (sig == 1 and frz > fr_z_max) or (sig == -1 and frz < -fr_z_max):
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
                    notional = min(equity * (max_lev_cap / max_slots), (equity / max_slots) * target_vol)
                    if notional < min_notional_for(sym):
                        skips += 1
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
    return {"n": len(closed), "skip": skips, "wr": wr, "pf": pf, "eq": equity, "dd": max_dd, "mo": mo, "day": day}


def run_top100_4h_hybrid(
    data, ts_start, ts_end, mode="squeeze_maker",
    max_slots=4, risk_pct=0.03, sl_pct=0.06, tp_pct=0.14, max_slot_lev=1.5,
    pullback_pct=0.003,
):
    """
    Top-100 4H Hybrid Strategies:
      - mode='squeeze_maker': sqz_fire_long/short + 1D EMA20>EMA50 alignment + 0.3% Maker Limit Fill
      - mode='don_maker': Donchian20 4H breakout + er_4h > 0.25 + 1D EMA alignment + 0.3% Maker Limit Fill
      - mode='funding_sweep': Extreme fr_z (>1.8 / <-1.8) + bull_sweep/bear_sweep or bull_div/bear_div
    """
    ts = data["timestamps"]
    symbols = data["symbols"]
    assets = data["assets"]

    mask = np.where((ts >= ts_start) & (ts < ts_end))[0].tolist()
    days = len(mask) / 24.0
    months = days / 30.4375
    equity = START_100
    peak_mtm = START_100
    max_dd = 0.0
    positions = {}
    pending = []  # maker limit orders placed for 1 bar
    closed = []
    skips = 0
    isnan = math.isnan

    for i in mask:
        if i < 200:
            continue
        # Real historical funding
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

        # Check pending maker limit orders against bar i [low, high]
        if pending and equity >= 15.0:
            for ord_ in pending:
                if len(positions) >= max_slots:
                    break
                sym, side, lim_px, notional = ord_
                if sym in positions:
                    continue
                a = assets[sym]
                hi = float(a["high"][i])
                lo = float(a["low"][i])
                op = float(a["open"][i])
                if isnan(hi) or isnan(lo) or isnan(op):
                    continue
                filled = (lo <= lim_px and op >= lim_px) if side == 1 else (hi >= lim_px and op <= lim_px)
                if filled:
                    qty = notional / lim_px
                    ef = notional * MAKER_FEE
                    equity -= ef
                    sl_px = lim_px * (1.0 - sl_pct) if side == 1 else lim_px * (1.0 + sl_pct)
                    tp_px = lim_px * (1.0 + tp_pct) if side == 1 else lim_px * (1.0 - tp_pct)
                    positions[sym] = {"side": side, "qty": qty, "entry_px": lim_px, "fees": ef, "sl": sl_px, "tp": tp_px, "pk": lim_px}
            pending = []

        # Manage open positions on 1H bars (SL/TP/Trail)
        for sym in list(positions.keys()):
            pos = positions[sym]
            a = assets[sym]
            hi = float(a["high"][i])
            lo = float(a["low"][i])
            cl = float(a["close"][i])
            if isnan(hi) or isnan(lo) or isnan(cl):
                continue
            if pos["side"] == 1:
                pos["pk"] = max(pos["pk"], hi)
                trail_sl = max(pos["sl"], pos["pk"] * (1.0 - sl_pct))
                hit_sl = lo <= trail_sl
                hit_tp = hi >= pos["tp"]
            else:
                pos["pk"] = min(pos["pk"], lo)
                trail_sl = min(pos["sl"], pos["pk"] * (1.0 + sl_pct))
                hit_sl = hi >= trail_sl
                hit_tp = lo <= pos["tp"]
            if hit_sl or hit_tp:
                ex_raw = trail_sl if hit_sl else pos["tp"]
                ex_px = ex_raw * (1.0 - SLIPPAGE) if (pos["side"] == 1 and hit_sl) else (ex_raw * (1.0 + SLIPPAGE) if (pos["side"] == -1 and hit_sl) else ex_raw)
                fee_r = TAKER_FEE if hit_sl else MAKER_FEE
                gp = pos["qty"] * (ex_px - pos["entry_px"]) * pos["side"]
                ef = (pos["qty"] * ex_px) * fee_r
                equity += (gp - ef)
                closed.append(gp - ef - pos["fees"])
                del positions[sym]

        # Generate new signals on 4H closes (bar i-1)
        if len(positions) < max_slots and equity >= 15.0:
            candidates = []
            for sym in symbols:
                if sym in positions:
                    continue
                a = assets[sym]
                if not a["active"][i - 1] or not a["is_4h_close"][i - 1]:
                    continue
                o_px = float(a["open"][i])
                if isnan(o_px) or o_px <= 0:
                    continue
                c1d = float(a["c_1d"][i - 1])
                e20 = float(a["e20_1d"][i - 1])
                e50 = float(a["e50_1d"][i - 1])
                er = float(a["er_4h"][i - 1])
                frz = float(a["fr_z"][i - 1])
                if isnan(c1d) or isnan(e50):
                    continue

                side = 0
                score = 0.0
                if mode == "squeeze_maker":
                    if a["sqz_fire_long"][i - 1] and c1d > e20 and e20 > e50 and (isnan(frz) or frz < 2.0):
                        side = 1
                        score = er if not isnan(er) else 0.3
                    elif a["sqz_fire_short"][i - 1] and c1d < e20 and e20 < e50 and (isnan(frz) or frz > -2.0):
                        side = -1
                        score = er if not isnan(er) else 0.3
                elif mode == "don_maker":
                    c4 = float(a["c4_prev"][i - 1])
                    dhi = float(a["don20_hi"][i - 1])
                    dlo = float(a["don20_lo"][i - 1])
                    if not isnan(dhi) and not isnan(er) and er > 0.25:
                        if c4 > dhi and c1d > e20 and e20 > e50 and (isnan(frz) or frz < 2.0):
                            side = 1
                            score = er
                        elif c4 < dlo and c1d < e20 and e20 < e50 and (isnan(frz) or frz > -2.0):
                            side = -1
                            score = er
                elif mode == "funding_sweep":
                    if not isnan(frz):
                        if frz <= -1.8 and (a["bull_sweep"][i - 1] or a["bull_div"][i - 1]):
                            side = 1
                            score = abs(frz)
                        elif frz >= 1.8 and (a["bear_sweep"][i - 1] or a["bear_div"][i - 1]):
                            side = -1
                            score = abs(frz)

                if side != 0:
                    candidates.append((score, sym, side, o_px))

            if candidates:
                candidates.sort(reverse=True)
                for _, sym, side, o_px in candidates[: max_slots - len(positions)]:
                    notional = min(equity * max_slot_lev, (equity * risk_pct) / sl_pct)
                    if notional < min_notional_for(sym):
                        skips += 1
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
                        tp_px = en_px * (1.0 + tp_pct) if side == 1 else en_px * (1.0 - tp_pct)
                        positions[sym] = {"side": side, "qty": qty, "entry_px": en_px, "fees": ef, "sl": sl_px, "tp": tp_px, "pk": en_px}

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
    return {"n": len(closed), "skip": skips, "wr": wr, "pf": pf, "eq": equity, "dd": max_dd, "mo": mo, "day": day}


def fmt(lbl, r):
    return f"{lbl:<48} | N={r['n']:>4} | WR={r['wr']:>4.1f}% | PF={r['pf']:>4.2f} | Eq=${r['eq']:>7.2f} | {r['day']:>+5.2f}%/d | {r['mo']:>+5.2f}%/mo | DD={r['dd']:>4.1f}%"


def main():
    t0 = time.time()
    print(f"Loading 100-coin 5Y dataset from {PKL_100}...")
    with open(PKL_100, "rb") as f:
        data = pickle.load(f)

    tests = [
        ("Top100-TSMOM s=10 tv=1.0 cap=4x fr_z<2.5", lambda s, e: run_top100_selective_tsmom(data, s, e, 10, 1.0, 4.0, 0.0, 2.5, False)),
        ("Top100-TSMOM s=10 tv=1.2 cap=4.5x er>0.25 fr<2", lambda s, e: run_top100_selective_tsmom(data, s, e, 10, 1.2, 4.5, 0.25, 2.0, False)),
        ("Top100-TSMOM s=12 tv=1.2 cap=4.5x BreadthTilt", lambda s, e: run_top100_selective_tsmom(data, s, e, 12, 1.2, 4.5, 0.20, 2.0, True)),
        ("Top100-Squeeze4H +1D-EMA +0.3%Maker s=4 r=3%", lambda s, e: run_top100_4h_hybrid(data, s, e, "squeeze_maker", 4, 0.03, 0.06, 0.16, 1.5, 0.003)),
        ("Top100-Squeeze4H +1D-EMA Taker      s=4 r=3%", lambda s, e: run_top100_4h_hybrid(data, s, e, "squeeze_maker", 4, 0.03, 0.06, 0.16, 1.5, 0.0)),
        ("Top100-Don20-4H +ER>0.25 +0.3%Maker s=4 r=3%", lambda s, e: run_top100_4h_hybrid(data, s, e, "don_maker", 4, 0.03, 0.06, 0.18, 1.5, 0.003)),
        ("Top100-ExtremeFunding(fr_z)+Sweep/Div Taker s=4", lambda s, e: run_top100_4h_hybrid(data, s, e, "funding_sweep", 4, 0.03, 0.05, 0.12, 1.5, 0.0)),
    ]

    print("=== $100 TOP-100 MULTI-FACTOR HYBRIDS: IN-SAMPLE (2021-12 -> 2024-07) ===")
    passers = []
    for lbl, fn in tests:
        r_is = fn(IS_START_MS, SPLIT_MS)
        ok = r_is["pf"] >= 1.15 and r_is["eq"] > START_100 and r_is["dd"] <= 55.0 and r_is["n"] >= 60
        print(f"[{'PASS' if ok else 'FAIL'}] {fmt(lbl, r_is)}")
        if ok:
            passers.append((lbl, fn, r_is))

    print(f"\n=== ONE-SHOT OOS (2024-07 -> 2026-11) & FULL 5Y FOR {len(passers)} PASSERS ===")
    for lbl, fn, r_is in passers:
        r_oos = fn(SPLIT_MS, OOS_END_MS)
        r_5y = fn(IS_START_MS, OOS_END_MS)
        print(f"--- {lbl} ---")
        print("  " + fmt("IS  (21-12->24-07)", r_is))
        print("  " + fmt("OOS (24-07->26-11)", r_oos))
        print("  " + fmt("5Y  (21-12->26-11)", r_5y))

    print(f"\nDone in {time.time()-t0:.1f}s.")


if __name__ == "__main__":
    main()
