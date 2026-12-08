"""
Fresh 15m Binance Futures Data Fetch + Backtest for $100 Capital (2025-01 -> 2026-12):
Downloads real 15m klines from fapi.binance.com (independent of 5Y 1H/4H cache)
and tests:
  1. 1H EMA50/200 Trend + 15m EMA20 Pullback (1.5R / 2.0R / 2.5R TP, BE at 1R)
  2. 15m Volatility Compression + 8H (32-bar) Breakout
  3. 1H Trend + 15m RSI(2) Pullback
Zero lookahead, 0.20% RT (0.05% slip + 0.05% taker/side) + 0.03%/day funding.
"""

import json
import math
import pickle
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

CACHE_15M = Path(r"d:\TOOL DUNG CODE\bottradecrypto\research\quant_audit_2026_12\cache_15m_fresh.pkl")
SYMBOLS_6 = ["SOLUSDT", "XRPUSDT", "DOGEUSDT", "AVAXUSDT", "LINKUSDT", "ADAUSDT"]
START_MS = int(datetime(2025, 1, 1, tzinfo=timezone.utc).timestamp() * 1000)
END_MS = int(datetime(2026, 12, 8, tzinfo=timezone.utc).timestamp() * 1000)
SPLIT_15M_MS = int(datetime(2026, 1, 1, tzinfo=timezone.utc).timestamp() * 1000)

SLIPPAGE = 0.0005
TAKER_FEE = 0.0005
START_100 = 100.0


def fetch_klines_15m(symbol, start_ms, end_ms):
    rows = []
    cur = start_ms
    while cur < end_ms:
        url = f"https://fapi.binance.com/fapi/v1/klines?symbol={symbol}&interval=15m&startTime={cur}&endTime={end_ms}&limit=1500"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        if not data:
            break
        rows.extend(data)
        last_open = int(data[-1][0])
        if last_open <= cur:
            break
        cur = last_open + 15 * 60 * 1000
        if len(data) < 1500:
            break
    return rows


def load_or_fetch_15m():
    if CACHE_15M.exists():
        print(f"Loading cached fresh 15m data from {CACHE_15M}...")
        with open(CACHE_15M, "rb") as f:
            return pickle.load(f)

    print("Downloading fresh 15m klines (2025-01 -> 2026-12) from Binance Futures...")
    raw = {}
    for sym in SYMBOLS_6:
        r = fetch_klines_15m(sym, START_MS, END_MS)
        print(f"  {sym}: {len(r)} 15m bars")
        raw[sym] = r
    with open(CACHE_15M, "wb") as f:
        pickle.dump(raw, f)
    return raw


def ema(arr, period):
    out = np.full(len(arr), np.nan)
    k = 2.0 / (period + 1.0)
    out[0] = arr[0]
    for i in range(1, len(arr)):
        out[i] = arr[i] * k + out[i - 1] * (1.0 - k)
    return out


def atr_arr(h, l, c, period=14):
    n = len(c)
    tr = np.zeros(n)
    tr[0] = h[0] - l[0]
    for i in range(1, n):
        tr[i] = max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1]))
    out = np.full(n, np.nan)
    out[period - 1] = np.mean(tr[:period])
    for i in range(period, n):
        out[i] = (out[i - 1] * (period - 1) + tr[i]) / period
    return out


def prepare_15m(raw):
    # Align on common 15m timestamps
    ts_set = sorted(set(int(r[0]) for r in raw[SYMBOLS_6[0]]))
    ts_arr = np.array(ts_set, dtype=np.int64)
    ts_to_idx = {t: i for i, t in enumerate(ts_set)}
    n = len(ts_arr)
    sym_data = {}
    for sym in SYMBOLS_6:
        o = np.full(n, np.nan)
        h = np.full(n, np.nan)
        l = np.full(n, np.nan)
        c = np.full(n, np.nan)
        v = np.full(n, np.nan)
        for row in raw[sym]:
            idx = ts_to_idx.get(int(row[0]))
            if idx is not None:
                o[idx] = float(row[1])
                h[idx] = float(row[2])
                l[idx] = float(row[3])
                c[idx] = float(row[4])
                v[idx] = float(row[5])
        # Forward-fill gaps gently? Skip NaN bars in loop.
        c_ff = np.copy(c)
        for i in range(1, n):
            if np.isnan(c_ff[i]):
                c_ff[i] = c_ff[i - 1]
                h[i] = c_ff[i]
                l[i] = c_ff[i]
                o[i] = c_ff[i]
        e15_20 = ema(c_ff, 20)
        e1h_50 = ema(c_ff, 50 * 4)
        e1h_200 = ema(c_ff, 200 * 4)
        a15 = atr_arr(h, l, c_ff, 14)
        a15_ma = np.full(n, np.nan)
        for i in range(50, n):
            a15_ma[i] = np.mean(a15[i - 49 : i + 1])
        hi32 = np.full(n, np.nan)
        lo32 = np.full(n, np.nan)
        for i in range(32, n):
            hi32[i] = np.max(h[i - 32 : i])
            lo32[i] = np.min(l[i - 32 : i])
        # RSI(2)
        rsi2 = np.full(n, np.nan)
        diffs = np.diff(c_ff, prepend=c_ff[0])
        g = np.maximum(diffs, 0.0)
        lo_d = np.maximum(-diffs, 0.0)
        ag, al = 0.0, 0.0
        for i in range(1, n):
            ag = (ag + g[i]) / 2.0
            al = (al + lo_d[i]) / 2.0
            if i >= 5:
                rsi2[i] = 100.0 - 100.0 / (1.0 + (ag / al if al > 1e-12 else 999.0))
        sym_data[sym] = {
            "o": o, "h": h, "l": l, "c": c_ff, "v": v,
            "e15_20": e15_20, "e1h_50": e1h_50, "e1h_200": e1h_200,
            "atr": a15, "atr_ma": a15_ma, "hi32": hi32, "lo32": lo32, "rsi2": rsi2,
        }
    return ts_arr, sym_data


def run_15m_strat(
    ts_arr, sym_data, ts_start, ts_end, mode="pullback",
    rr=2.0, sl_atr=1.5, max_slots=3, risk_pct=0.03, max_slot_lev=2.0,
    be_at_1r=True, stale_bars=48,
):
    mask = np.where((ts_arr >= ts_start) & (ts_arr < ts_end))[0]
    days = len(mask) / 96.0
    months = days / 30.4375
    equity = START_100
    peak_mtm = START_100
    max_dd = 0.0
    positions = {}
    closed = []
    skips = 0
    isnan = math.isnan

    for step_i, idx in enumerate(mask):
        if idx < 805:
            continue
        # Funding every 32 bars (8h)
        if step_i % 32 == 0 and positions:
            for sym, pos in positions.items():
                o_px = sym_data[sym]["o"][idx]
                if not isnan(o_px):
                    fc = (pos["qty"] * o_px) * 0.0001
                    equity -= fc
                    pos["entry_fee"] += fc

        candidates = []
        k = idx - 1  # Strictly closed prior 15m bar!
        for sym in SYMBOLS_6:
            d = sym_data[sym]
            o_px = d["o"][idx]
            if isnan(o_px):
                continue
            c = float(d["c"][k])
            o_prev = float(d["o"][k])
            h = float(d["h"][k])
            l = float(d["l"][k])
            e20 = float(d["e15_20"][k])
            e50 = float(d["e1h_50"][k])
            e200 = float(d["e1h_200"][k])
            atr = float(d["atr"][k])
            if isnan(atr) or atr <= 0:
                continue

            if sym in positions:
                pos = positions[sym]
                pos["age"] += 1
                if be_at_1r and not pos["be"]:
                    if (pos["side"] == 1 and h >= pos["entry_px"] + pos["sl_dist"]) or (pos["side"] == -1 and l <= pos["entry_px"] - pos["sl_dist"]):
                        pos["sl"] = pos["entry_px"]
                        pos["be"] = True
                hit_sl = (l <= pos["sl"]) if pos["side"] == 1 else (h >= pos["sl"])
                hit_tp = (h >= pos["tp"]) if pos["side"] == 1 else (l <= pos["tp"])
                stale = pos["age"] >= stale_bars
                if hit_sl or hit_tp or stale:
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

            if mode == "pullback":
                # 1H trend up + 15m touches 20EMA + bullish close back above 20EMA
                if c > e50 and e50 > e200 and l <= e20 and c > e20 and c > o_prev:
                    candidates.append(((c - o_prev) / atr, sym, 1, atr, o_px))
                elif c < e50 and e50 < e200 and h >= e20 and c < e20 and c < o_prev:
                    candidates.append(((o_prev - c) / atr, sym, -1, atr, o_px))
            elif mode == "volcomp":
                if atr < float(d["atr_ma"][k]):
                    if c > float(d["hi32"][k]):
                        candidates.append(((c - float(d["hi32"][k])) / atr, sym, 1, atr, o_px))
                    elif c < float(d["lo32"][k]):
                        candidates.append(((float(d["lo32"][k]) - c) / atr, sym, -1, atr, o_px))
            elif mode == "rsi2":
                rsi = float(d["rsi2"][k])
                if not isnan(rsi):
                    if c > e200 and e50 > e200 and rsi < 10.0:
                        candidates.append((10.0 - rsi, sym, 1, atr, o_px))
                    elif c < e200 and e50 < e200 and rsi > 90.0:
                        candidates.append((rsi - 90.0, sym, -1, atr, o_px))

        if len(positions) < max_slots and candidates and equity >= 10.0:
            candidates.sort(reverse=True)
            for _, sym, side, atr, o_px in candidates:
                if len(positions) >= max_slots:
                    break
                sl_dist = sl_atr * atr
                sl_pct = min(0.06, max(0.005, sl_dist / o_px))
                notional = min(equity * max_slot_lev, (equity * risk_pct) / sl_pct)
                if notional < 5.0:
                    skips += 1
                    continue
                en_px = o_px * (1.0 + SLIPPAGE) if side == 1 else o_px * (1.0 - SLIPPAGE)
                qty = notional / en_px
                ef = notional * TAKER_FEE
                equity -= ef
                sl_px = en_px - sl_dist if side == 1 else en_px + sl_dist
                tp_px = en_px + rr * sl_dist if side == 1 else en_px - rr * sl_dist
                positions[sym] = {"side": side, "qty": qty, "entry_px": en_px, "entry_fee": ef, "sl": sl_px, "tp": tp_px, "sl_dist": sl_dist, "be": False, "age": 0}

        un = sum(
            p["qty"] * (sym_data[s]["c"][idx] - p["entry_px"]) * p["side"]
            for s, p in positions.items()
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
    mo = ((equity / START_100) ** (1.0 / months) - 1.0) * 100.0 if equity > 0 and months > 0 else -100.0
    day = ((equity / START_100) ** (1.0 / days) - 1.0) * 100.0 if equity > 0 and days > 0 else -100.0
    return {"n": len(closed), "wr": wr, "pf": pf, "eq": equity, "dd": max_dd, "mo": mo, "day": day}


def fmt15(lbl, r):
    return f"{lbl:<44} | N={r['n']:>4} | WR={r['wr']:>4.1f}% | PF={r['pf']:>4.2f} | Eq=${r['eq']:>7.2f} | {r['day']:>+5.2f}%/d | {r['mo']:>+5.2f}%/mo | DD={r['dd']:>4.1f}%"


def main():
    t0 = time.time()
    raw = load_or_fetch_15m()
    ts_arr, sym_data = prepare_15m(raw)

    print("=== FRESH 15m BACKTEST ON $100 (2025-01 -> 2026-12, 23 months | 0.20% RT + Funding) ===")
    configs = [
        ("15m Pullback 1.5R BE sl=1.5ATR r=3%", "pullback", 1.5, 1.5, 3, 0.03, True, 48),
        ("15m Pullback 2.0R BE sl=1.5ATR r=3%", "pullback", 2.0, 1.5, 3, 0.03, True, 64),
        ("15m Pullback 2.5R noBE sl=2.0ATR r=3%", "pullback", 2.5, 2.0, 3, 0.03, False, 64),
        ("15m VolComp8h 2.0R noBE sl=1.5ATR r=3%", "volcomp", 2.0, 1.5, 3, 0.03, False, 48),
        ("15m VolComp8h 2.5R BE sl=2.0ATR r=3%", "volcomp", 2.5, 2.0, 3, 0.03, True, 64),
        ("15m RSI2<10 1.5R noBE sl=2.0ATR r=3%", "rsi2", 1.5, 2.0, 3, 0.03, False, 32),
        ("15m RSI2<10 2.0R noBE sl=2.0ATR r=3%", "rsi2", 2.0, 2.0, 3, 0.03, False, 48),
    ]
    for lbl, mode, rr, sla, slt, rp, be, st in configs:
        r_is = run_15m_strat(ts_arr, sym_data, START_MS, SPLIT_15M_MS, mode, rr, sla, slt, rp, 2.0, be, st)
        r_oos = run_15m_strat(ts_arr, sym_data, SPLIT_15M_MS, END_MS, mode, rr, sla, slt, rp, 2.0, be, st)
        r_all = run_15m_strat(ts_arr, sym_data, START_MS, END_MS, mode, rr, sla, slt, rp, 2.0, be, st)
        print(f"--- {lbl} ---")
        print("  " + fmt15("2025 (IS )", r_is))
        print("  " + fmt15("2026 (OOS)", r_oos))
        print("  " + fmt15("ALL  (23m)", r_all))

    print(f"\nDone in {time.time()-t0:.1f}s.")


if __name__ == "__main__":
    main()
