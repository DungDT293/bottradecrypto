"""
5-Year (1,825 days) Binance Futures Walk-Forward Backtest:
Compares Baseline (Strict BE), SoftBE 0.60R, SoftBE 0.45R, and New (SoftBE 0.45R + TimeStop 24h)
with both Compounding ($500 start, 2.5% risk) and Fixed-Size ($12.50/trade) + Yearly breakdown.
"""

import bisect
import datetime
import json
import pickle
import sys
import time
import urllib.request
from pathlib import Path

REPO_ROOT = Path(r"d:\TOOL DUNG CODE\bottradecrypto")
SCRATCH_DIR = Path(r"C:\Users\Admin\.gemini\antigravity\brain\892fef53-13ba-4f16-b79f-a9e279f40774\scratch")
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(SCRATCH_DIR))

import backtest_tp1_be_comparison as bt
from config.config import load_config
from services.quantum_ai_engine import (
    QuantumAIEngine,
    apply_cross_sectional_breadth,
    apply_cross_sectional_rs_ranks,
)

SYMBOLS = [
    "BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT",
    "ADAUSDT", "DOGEUSDT", "AVAXUSDT", "LINKUSDT", "AAVEUSDT",
    "DOTUSDT", "LTCUSDT", "UNIUSDT", "ATOMUSDT", "ETCUSDT",
    "NEARUSDT", "FILUSDT", "OPUSDT",
]

DAYS = 1825  # 5 years
CACHE_FILE = SCRATCH_DIR / "cache_5y_18syms.pkl"


def fetch_klines_5y(symbol: str, interval: str, days: int):
    now_ms = int(time.time() * 1000)
    start_ms = now_ms - days * 86400 * 1000
    all_k = []
    cur = start_ms
    while cur < now_ms:
        url = f"https://fapi.binance.com/fapi/v1/klines?symbol={symbol}&interval={interval}&startTime={cur}&limit=1500"
        batch = None
        for attempt in range(6):
            try:
                time.sleep(0.09)
                with urllib.request.urlopen(url, timeout=15) as r:
                    batch = json.loads(r.read().decode())
                break
            except Exception as e:
                if "429" in str(e) or "418" in str(e):
                    time.sleep(3.0 * (attempt + 1))
                elif attempt == 5:
                    raise
                else:
                    time.sleep(0.5)
        if not batch:
            break
        all_k.extend(batch)
        last_open = int(batch[-1][0])
        if last_open <= cur or len(batch) < 1000:
            break
        cur = last_open + 1
    return [k for k in all_k if int(k[6]) < now_ms]


def load_or_download():
    if CACHE_FILE.exists():
        print(f"Loading cached 5Y klines from {CACHE_FILE}...", flush=True)
        with open(CACHE_FILE, "rb") as f:
            return pickle.load(f)

    print(f"Downloading 5Y ({DAYS}d) Binance Futures 1H/4H/2H/1D klines for {len(SYMBOLS)} symbols...", flush=True)
    t0 = time.time()
    data_1h, idx_1h, idx_4h, idx_2h, idx_1d = {}, {}, {}, {}, {}
    for i, sym in enumerate(SYMBOLS, 1):
        k1h = fetch_klines_5y(sym, "1h", DAYS + 15)
        k4h = fetch_klines_5y(sym, "4h", DAYS + 30)
        k2h = fetch_klines_5y(sym, "2h", DAYS + 15)
        k1d = fetch_klines_5y(sym, "1d", DAYS + 45)
        data_1h[sym] = {int(k[0]): k for k in k1h}
        idx_1h[sym] = ([int(k[0]) for k in k1h], k1h)
        idx_4h[sym] = ([int(k[6]) for k in k4h], k4h)
        idx_2h[sym] = ([int(k[6]) for k in k2h], k2h)
        idx_1d[sym] = ([int(k[6]) for k in k1d], k1d)
        print(f"  [{i}/{len(SYMBOLS)}] {sym}: 1h={len(k1h)} bars", flush=True)

    bundle = (data_1h, idx_1h, idx_4h, idx_2h, idx_1d)
    with open(CACHE_FILE, "wb") as f:
        pickle.dump(bundle, f)
    print(f"Downloaded & cached in {time.time()-t0:.1f}s.", flush=True)
    return bundle


def sim_5y(setups_by_bar, data_1h, sim_ts, soft_be_r, time_stop_h=None, compound=True, label=""):
    start_cap = 500.0
    equity = start_cap
    peak_eq = equity
    max_dd = 0.0
    risk_pct = 0.025
    fee_rate = 0.0004
    open_pos = []
    closed = []

    for ts in sim_ts:
        still_open = []
        for pos in open_pos:
            pos["age_h"] += 1
            bar = data_1h[pos["symbol"]].get(ts)
            if bar is None:
                still_open.append(pos)
                continue
            hi, lo, cl = float(bar[2]), float(bar[3]), float(bar[4])
            side, entry, sl, sl_dist = pos["side"], pos["entry"], pos["sl"], pos["sl_dist"]

            if (lo <= sl) if side == "LONG" else (hi >= sl):
                pnl_r = ((sl - entry) / sl_dist) if side == "LONG" else ((entry - sl) / sl_dist)
                gross = pos["rem_weight"] * pos["risk_usd"] * pnl_r
                fees = pos["notional_usd"] * pos["rem_weight"] * fee_rate
                pos["realized_usd"] += (gross - fees)
                equity += (gross - fees)
                pos["exit_reason"] = "BE" if pos["be_active"] else "SL"
                pos["close_ts"] = ts
                closed.append(pos)
                continue

            if not pos["tp1_hit"] and ((hi >= pos["tp1"]) if side == "LONG" else (lo <= pos["tp1"])):
                w = 0.35
                gross = w * pos["risk_usd"] * 1.60
                fees = pos["notional_usd"] * w * fee_rate
                pos["realized_usd"] += (gross - fees)
                equity += (gross - fees)
                pos["rem_weight"] -= w
                pos["tp1_hit"] = True
                be_p = entry * (1.0015 if side == "LONG" else 0.9985)
                if (side == "LONG" and be_p > pos["sl"]) or (side == "SHORT" and be_p < pos["sl"]):
                    pos["sl"] = be_p
                    pos["be_active"] = True

            if pos["tp1_hit"] and not pos["tp2_hit"] and ((hi >= pos["tp2"]) if side == "LONG" else (lo <= pos["tp2"])):
                w = 0.35
                gross = w * pos["risk_usd"] * 2.80
                fees = pos["notional_usd"] * w * fee_rate
                pos["realized_usd"] += (gross - fees)
                equity += (gross - fees)
                pos["rem_weight"] -= w
                pos["tp2_hit"] = True

            if pos["tp2_hit"] and pos["rem_weight"] > 0 and ((hi >= pos["tp3"]) if side == "LONG" else (lo <= pos["tp3"])):
                w = pos["rem_weight"]
                gross = w * pos["risk_usd"] * 4.50
                fees = pos["notional_usd"] * w * fee_rate
                pos["realized_usd"] += (gross - fees)
                equity += (gross - fees)
                pos["rem_weight"] = 0.0
                pos["exit_reason"] = "TP3"
                pos["close_ts"] = ts
                closed.append(pos)
                continue

            if soft_be_r is not None and not pos["be_active"] and not pos["tp1_hit"]:
                fav_r = ((hi - entry) / sl_dist) if side == "LONG" else ((entry - lo) / sl_dist)
                if fav_r >= soft_be_r:
                    be_p = entry * (1.0015 if side == "LONG" else 0.9985)
                    if (side == "LONG" and be_p > pos["sl"]) or (side == "SHORT" and be_p < pos["sl"]):
                        pos["sl"] = be_p
                        pos["be_active"] = True

            if time_stop_h is not None and not pos["tp1_hit"] and pos["age_h"] >= time_stop_h:
                pnl_r = ((cl - entry) / sl_dist) if side == "LONG" else ((entry - cl) / sl_dist)
                gross = pos["rem_weight"] * pos["risk_usd"] * pnl_r
                fees = pos["notional_usd"] * pos["rem_weight"] * fee_rate
                pos["realized_usd"] += (gross - fees)
                equity += (gross - fees)
                pos["exit_reason"] = "TIME"
                pos["close_ts"] = ts
                closed.append(pos)
                continue

            still_open.append(pos)
        open_pos = still_open

        if equity > peak_eq:
            peak_eq = equity
        dd = (peak_eq - equity) / peak_eq * 100.0 if peak_eq > 0 else 0.0
        if dd > max_dd:
            max_dd = dd

        if len(open_pos) < 3 and ts in setups_by_bar:
            open_syms = {p["symbol"] for p in open_pos}
            for s in setups_by_bar[ts]:
                if len(open_pos) >= 3:
                    break
                if s["symbol"] in open_syms:
                    continue
                entry, sl = s["entry_price"], s["stop_loss"]
                sl_dist = abs(entry - sl)
                if sl_dist <= 0:
                    continue
                side = s["direction"]
                risk_usd = (equity * risk_pct) if compound else (start_cap * risk_pct)
                notional_usd = risk_usd / (sl_dist / entry)
                entry_fee = notional_usd * fee_rate
                equity -= entry_fee
                open_pos.append({
                    "symbol": s["symbol"], "side": side, "entry": entry, "sl": sl, "sl_dist": sl_dist,
                    "tp1": entry + sl_dist*1.60 if side=="LONG" else entry - sl_dist*1.60,
                    "tp2": entry + sl_dist*2.80 if side == "LONG" else entry - sl_dist*2.80,
                    "tp3": entry + sl_dist*4.50 if side == "LONG" else entry - sl_dist*4.50,
                    "risk_usd": risk_usd, "notional_usd": notional_usd, "rem_weight": 1.0,
                    "tp1_hit": False, "tp2_hit": False, "be_active": False, "age_h": 0,
                    "realized_usd": -entry_fee, "exit_reason": None, "close_ts": ts,
                })
                open_syms.add(s["symbol"])

    wins = [t for t in closed if t["realized_usd"] > 0]
    losses = [t for t in closed if t["realized_usd"] < 0]
    pf = sum(t["realized_usd"] for t in wins) / abs(sum(t["realized_usd"] for t in losses)) if losses else 99.9
    net_ret = (equity - start_cap) / start_cap * 100.0
    wr = len(wins) / len(closed) * 100.0 if closed else 0.0

    monthly, yearly = {}, {}
    for t in closed:
        dt = datetime.datetime.fromtimestamp(t["close_ts"] / 1000)
        ym = dt.strftime("%Y-%m")
        yr = dt.strftime("%Y")
        monthly[ym] = monthly.get(ym, 0.0) + t["realized_usd"]
        yearly[yr] = yearly.get(yr, 0.0) + t["realized_usd"]
    green_m = sum(1 for v in monthly.values() if v > 0)
    tot_m = len(monthly)
    yr_str = " ".join(f"{y}:{v:+.0f}$" for y, v in sorted(yearly.items()))
    print(f"{label:<32} | N={len(closed):>4} | WR={wr:>5.1f}% | PF={pf:>4.2f} | Net={net_ret:>+8.1f}% (${equity-start_cap:>+10.1f}) | MaxDD={max_dd:>5.2f}% | Months={green_m}/{tot_m} | {yr_str}", flush=True)


def main():
    data_1h, idx_1h, idx_4h, idx_2h, idx_1d = load_or_download()
    sim_ts = idx_1h["BTCUSDT"][0][200:]
    scan_ts = sim_ts[::4]  # Check entries at every 4H bar across 5 years, simulate exits every 1H bar
    cfg = load_config(str(REPO_ROOT / "config.yaml"))
    engine = QuantumAIEngine(cfg, None)

    print(f"Scanning {len(scan_ts)} 4H bars (~{len(sim_ts)//24} days / 5 years) across {len(SYMBOLS)} pairs...", flush=True)
    setups_by_bar = {}
    t1 = time.time()

    for idx_s, ts in enumerate(scan_ts):
        snapshots = []
        btc_trend_4h = None
        for sym in SYMBOLS:
            t1_arr, k1_arr = idx_1h[sym]
            i1 = bisect.bisect_right(t1_arr, ts)
            if i1 < 60:
                continue
            t4_arr, k4_arr = idx_4h[sym]
            i4 = bisect.bisect_right(t4_arr, ts)
            if i4 < 60:
                continue
            t2_arr, k2_arr = idx_2h[sym]
            i2 = bisect.bisect_right(t2_arr, ts)
            t1d_arr, k1d_arr = idx_1d[sym]
            i1d = bisect.bisect_right(t1d_arr, ts)

            m = bt.build_snapshot(
                sym,
                k1_arr[max(0, i1 - 160):i1],
                k4_arr[max(0, i4 - 120):i4],
                k2_arr[max(0, i2 - 80):i2],
                k1d_arr[max(0, i1d - 60):i1d],
                btc_trend_4h,
            )
            if m:
                if sym == "BTCUSDT":
                    btc_trend_4h = m.get("trend_4h")
                snapshots.append(m)

        if len(snapshots) < 10:
            continue
        apply_cross_sectional_breadth(snapshots)
        apply_cross_sectional_rs_ranks(snapshots)

        bar_setups = []
        for m in snapshots:
            s = (
                engine.evaluate_hybrid_limit_pullback(m)
                or engine.evaluate_quantum_85pct_confluence(m)
                or engine.evaluate_admin_archetypes(m)
            )
            if s and s.get("has_setup"):
                bar_setups.append(s)
        if bar_setups:
            bar_setups.sort(key=lambda x: x.get("confidence", 0), reverse=True)
            setups_by_bar[ts] = bar_setups

        if (idx_s + 1) % 2500 == 0:
            print(f"  Progress: {idx_s+1}/{len(scan_ts)} bars ({time.time()-t1:.1f}s)...", flush=True)

    print(f"Scanned 5Y in {time.time()-t1:.1f}s. Bars with setups: {len(setups_by_bar)}\n", flush=True)

    print("=== CHE DO 1: KHONG LAI KEP - FIXED RISK $12.50/LENH (VON $500) ===")
    sim_5y(setups_by_bar, data_1h, sim_ts, soft_be_r=None, time_stop_h=None, compound=False, label="Baseline (Strict BE)")
    sim_5y(setups_by_bar, data_1h, sim_ts, soft_be_r=0.60, time_stop_h=None, compound=False, label="SoftBE @ 0.60R")
    sim_5y(setups_by_bar, data_1h, sim_ts, soft_be_r=0.45, time_stop_h=None, compound=False, label="SoftBE @ 0.45R")
    sim_5y(setups_by_bar, data_1h, sim_ts, soft_be_r=0.45, time_stop_h=24,   compound=False, label="NEW: SoftBE 0.45R + TS 24h")

    print("\n=== CHE DO 2: CO LAI KEP - COMPOUNDING 2.5%/LENH (VON $500) ===")
    sim_5y(setups_by_bar, data_1h, sim_ts, soft_be_r=None, time_stop_h=None, compound=True, label="Baseline (Strict BE)")
    sim_5y(setups_by_bar, data_1h, sim_ts, soft_be_r=0.60, time_stop_h=None, compound=True, label="SoftBE @ 0.60R")
    sim_5y(setups_by_bar, data_1h, sim_ts, soft_be_r=0.45, time_stop_h=None, compound=True, label="SoftBE @ 0.45R")
    sim_5y(setups_by_bar, data_1h, sim_ts, soft_be_r=0.45, time_stop_h=24,   compound=True, label="NEW: SoftBE 0.45R + TS 24h")


if __name__ == "__main__":
    main()
