"""
Deep 5-Year Audit of TSMOM Blend[7,14,21,30] + Vol-Scaling across:
  - Top 5 Majors, TSMOM-18, Top 35, Top 50, Top 100 Binance USD-M Futures
  - IS (2021-12 -> 2024-07), OOS (2024-07 -> 2026-12), Full 5Y + Funding Stress Test
  - Yearly, Quarterly, Monthly (60m), and Per-Coin PnL Breakdown.
Zero lookahead: signals computed on closed 1D bars (close_time <= ts), executed at next 1D open
with 0.05% slippage + 0.05% taker fee on both entry and exit (0.20% RT).
"""

import bisect
import concurrent.futures
import datetime
import json
import math
import pickle
import sys
import time
import urllib.request
from collections import defaultdict
from pathlib import Path

import numpy as np

CUR_SCRATCH = Path(r"C:\Users\Admin\.gemini\antigravity\brain\b36a7952-7554-4de1-b206-08e4a3e6f1f3\scratch")
OLD_SCRATCH = Path(r"C:\Users\Admin\.gemini\antigravity\brain\892fef53-13ba-4f16-b79f-a9e279f40774\scratch")
sys.path.insert(0, str(OLD_SCRATCH))
import backtest_5y as b5

CACHE_TOP100 = CUR_SCRATCH / "cache_5y_top100_1d.pkl"
START_CAP = 5000.0
SLIP = 0.0005
FEE = 0.0005
SPLIT_TS = int(datetime.datetime(2024, 7, 1, tzinfo=datetime.timezone.utc).timestamp() * 1000)
WARMUP_TS = int(datetime.datetime(2021, 12, 20, tzinfo=datetime.timezone.utc).timestamp() * 1000)


def fetch_json(url):
    with urllib.request.urlopen(url, timeout=15) as r:
        return json.loads(r.read().decode())


def get_top100_symbols():
    info = fetch_json("https://fapi.binance.com/fapi/v1/exchangeInfo")
    perps = {
        s["symbol"]
        for s in info.get("symbols", [])
        if s.get("contractType") == "PERPETUAL" and s.get("quoteAsset") == "USDT" and s.get("status") == "TRADING"
    }
    tickers = fetch_json("https://fapi.binance.com/fapi/v1/ticker/24hr")
    ranked = [
        (float(t.get("quoteVolume", 0.0)), t["symbol"])
        for t in tickers
        if t.get("symbol") in perps
    ]
    ranked.sort(reverse=True)
    top100 = [sym for _, sym in ranked[:100]]
    # Ensure all 18 core symbols are included in our cache dict
    for s in b5.SYMBOLS:
        if s not in top100:
            top100.append(s)
    return top100[:100], ranked[:100]


def fetch_1d_5y(sym, start_ms, now_ms):
    all_k = []
    cur = start_ms
    while cur < now_ms:
        url = f"https://fapi.binance.com/fapi/v1/klines?symbol={sym}&interval=1d&startTime={cur}&limit=1500"
        for att in range(5):
            try:
                batch = fetch_json(url)
                break
            except Exception:
                time.sleep(0.5 * (att + 1))
                batch = []
        if not batch:
            break
        all_k.extend(batch)
        last_open = int(batch[-1][0])
        if last_open <= cur or len(batch) < 1000:
            break
        cur = last_open + 1
    return sym, [k for k in all_k if int(k[6]) < now_ms]


def load_or_download_top100():
    if CACHE_TOP100.exists():
        with open(CACHE_TOP100, "rb") as f:
            return pickle.load(f)

    print("Fetching Top 100 Binance USD-M Perpetuals 5Y 1D klines...", flush=True)
    t0 = time.time()
    top100, _ = get_top100_symbols()
    now_ms = int(time.time() * 1000)
    start_ms = now_ms - 1870 * 86400 * 1000

    k1d_map = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=12) as ex:
        futs = [ex.submit(fetch_1d_5y, sym, start_ms, now_ms) for sym in top100]
        for fut in concurrent.futures.as_completed(futs):
            sym, k1d = fut.result()
            if len(k1d) >= 60:
                k1d_map[sym] = k1d

    bundle = (top100, k1d_map)
    with open(CACHE_TOP100, "wb") as f:
        pickle.dump(bundle, f)
    print(f"Downloaded {len(k1d_map)} symbols in {time.time()-t0:.1f}s.", flush=True)
    return bundle


def prepare_arrays(k1d_map, symbols):
    pre = {}
    for sym in symbols:
        k1d = k1d_map.get(sym)
        if not k1d:
            continue
        t_open = np.array([int(k[0]) for k in k1d], dtype=np.int64)
        t_close = np.array([int(k[6]) for k in k1d], dtype=np.int64)
        o = np.array([float(k[1]) for k in k1d], dtype=np.float64)
        c = np.array([float(k[4]) for k in k1d], dtype=np.float64)
        log_r = np.zeros_like(c)
        log_r[1:] = np.log(np.maximum(c[1:], 1e-12) / np.maximum(c[:-1], 1e-12))
        vol = np.full_like(c, np.nan)
        for i in range(20, len(c)):
            vol[i] = np.std(log_r[i - 19 : i + 1], ddof=1) * math.sqrt(365.0)
        d_map = {int(k[0]): (float(k[1]), float(k[4])) for k in k1d}
        pre[sym] = {
            "t_open": t_open, "t_close": t_close, "o": o, "c": c, "vol": vol, "d_map": d_map
        }
    return pre


def sim_tsmom_1d(
    pre, master_open_ts, symbols, label,
    ts_start=WARMUP_TS, ts_end=10**15,
    lbs=(7, 14, 21, 30), tv=0.35, max_gross=2.0, max_w=1.5,
    funding_per_day=0.0, long_only=False, compound=True,
):
    avail_syms = [s for s in symbols if s in pre]
    sim_ts = [int(t) for t in master_open_ts if ts_start <= t < ts_end]
    equity = START_CAP
    peak = START_CAP
    max_dd = 0.0
    max_dd_pct = 0.0

    positions = {}  # sym -> {side, qty, entry_px, entry_fee, open_ts}
    closed = []
    daily_eq = []
    monthly_pnl = defaultdict(float)
    per_coin_pnl = defaultdict(lambda: [0, 0, 0.0])  # N, wins, pnl

    for ts in sim_ts:
        # Daily funding deduction on active positions (if stress testing)
        if funding_per_day > 0 and positions:
            for sym, pos in positions.items():
                bar = pre[sym]["d_map"].get(ts)
                if bar is not None:
                    not_val = pos["qty"] * bar[0]
                    f_cost = not_val * funding_per_day
                    equity -= f_cost
                    pos["entry_fee"] += f_cost

        # Compute desired weights from closed 1D bars <= ts
        desired = {}
        tot_req = 0.0
        active_universe = 0
        for sym in avail_syms:
            d = pre[sym]
            if ts not in d["d_map"]:
                continue
            idx = bisect.bisect_right(d["t_close"], ts) - 1
            if idx < max(lbs):
                continue
            v = d["vol"][idx]
            if np.isnan(v) or v <= 1e-6:
                continue
            active_universe += 1
            c_now = d["c"][idx]
            sigs = []
            for lb in lbs:
                ret = c_now / d["c"][idx - lb] - 1.0
                sigs.append(1.0 if ret > 0 else (-1.0 if ret < 0 else 0.0))
            avg_s = sum(sigs) / len(sigs)
            side = 1 if avg_s > 0 else (0 if (long_only or avg_s == 0) else -1)
            if side != 0:
                desired[sym] = (side, avg_s, v)
            else:
                desired[sym] = (0, 0.0, v)

        n_active = max(1, active_universe)
        base_eq = equity if compound else START_CAP
        req_notionals = {}
        for sym, (side, avg_s, v) in desired.items():
            if side != 0:
                w_sc = min(tv / v, max_w)
                rn = (base_eq / n_active) * w_sc * abs(avg_s)
                req_notionals[sym] = (side, rn)
                tot_req += rn
            else:
                req_notionals[sym] = (0, 0.0)

        cap_not = base_eq * max_gross
        scale = min(1.0, cap_not / tot_req) if tot_req > 0 else 1.0

        for sym, (des_side, rn) in req_notionals.items():
            des_not = rn * scale
            open_px = pre[sym]["d_map"][ts][0]
            cur = positions.get(sym)

            if cur is not None and des_side != cur["side"]:
                cur_side = cur["side"]
                ex_px = open_px * (1.0 - SLIP) if cur_side == 1 else open_px * (1.0 + SLIP)
                gross = cur["qty"] * (ex_px - cur["entry_px"]) * cur_side
                ex_fee = (cur["qty"] * ex_px) * FEE
                net_delta = gross - ex_fee
                equity += net_delta
                tr_pnl = net_delta - cur["entry_fee"]
                ym = datetime.datetime.fromtimestamp(ts / 1000, tz=datetime.timezone.utc).strftime("%Y-%m")
                monthly_pnl[ym] += tr_pnl
                per_coin_pnl[sym][0] += 1
                if tr_pnl > 0:
                    per_coin_pnl[sym][1] += 1
                per_coin_pnl[sym][2] += tr_pnl
                closed.append(tr_pnl)
                del positions[sym]
                cur = None

            if cur is None and des_side != 0 and des_not >= 10.0 and equity > 50.0:
                en_px = open_px * (1.0 + SLIP) if des_side == 1 else open_px * (1.0 - SLIP)
                qty = des_not / en_px
                en_fee = des_not * FEE
                equity -= en_fee
                positions[sym] = {"side": des_side, "qty": qty, "entry_px": en_px, "entry_fee": en_fee}

        # End-of-day MTM at 1D close
        unpnl = 0.0
        for sym, pos in positions.items():
            bar = pre[sym]["d_map"].get(ts)
            if bar is not None:
                unpnl += pos["qty"] * (bar[1] - pos["entry_px"]) * pos["side"]
        mtm = equity + unpnl
        if mtm > peak:
            peak = mtm
        dd = peak - mtm
        if dd > max_dd:
            max_dd = dd
            max_dd_pct = dd / peak * 100.0 if peak > 0 else 0.0
        daily_eq.append((ts, mtm))

    # Close remaining at final close
    fin_ts = sim_ts[-1]
    ym_fin = datetime.datetime.fromtimestamp(fin_ts / 1000, tz=datetime.timezone.utc).strftime("%Y-%m")
    for sym, pos in list(positions.items()):
        bar = pre[sym]["d_map"].get(fin_ts)
        if bar is not None:
            cl_px = bar[1]
            ex_px = cl_px * (1.0 - SLIP) if pos["side"] == 1 else cl_px * (1.0 + SLIP)
            gross = pos["qty"] * (ex_px - pos["entry_px"]) * pos["side"]
            ex_fee = (pos["qty"] * ex_px) * FEE
            net_delta = gross - ex_fee
            equity += net_delta
            tr_pnl = net_delta - pos["entry_fee"]
            monthly_pnl[ym_fin] += tr_pnl
            per_coin_pnl[sym][0] += 1
            if tr_pnl > 0:
                per_coin_pnl[sym][1] += 1
            per_coin_pnl[sym][2] += tr_pnl
            closed.append(tr_pnl)

    wins = [p for p in closed if p > 0]
    losses = [p for p in closed if p < 0]
    gw, gl = sum(wins), abs(sum(losses))
    pf = gw / gl if gl > 0 else 99.9
    wr = len(wins) / max(1, len(closed)) * 100.0
    net = equity - START_CAP
    eq_vals = np.array([x[1] for x in daily_eq], dtype=np.float64)
    d_ret = np.diff(eq_vals) / np.maximum(eq_vals[:-1], 1e-9)
    sh = (np.mean(d_ret) / np.std(d_ret, ddof=1) * math.sqrt(365.0)) if len(d_ret) > 2 and np.std(d_ret, ddof=1) > 0 else 0.0

    print(f"{label:<44} | N={len(closed):>5} | WR={wr:>4.1f}% | PF={pf:>4.2f} | Net=${net:>+9.1f} ({net/START_CAP*100:>+6.1f}%) | MaxDD=${max_dd:>7.1f} ({max_dd_pct:>4.1f}%) | Sh={sh:>4.2f}")
    return {"daily_eq": daily_eq, "monthly_pnl": monthly_pnl, "per_coin_pnl": per_coin_pnl, "net": net, "pf": pf}


def print_periodic_breakdown(title, daily_eq):
    print(f"\n--- {title}: YEARLY / QUARTERLY / MONTHLY (MTM PnL $) ---")
    by_y = defaultdict(list)
    by_q = defaultdict(list)
    by_m = defaultdict(list)
    prev_eq = START_CAP
    for ts, eq in daily_eq:
        dt = datetime.datetime.fromtimestamp(ts / 1000, tz=datetime.timezone.utc)
        delta = eq - prev_eq
        prev_eq = eq
        y = str(dt.year)
        q = f"{dt.year}-Q{(dt.month - 1)//3 + 1}"
        m = dt.strftime("%Y-%m")
        by_y[y].append(delta)
        by_q[q].append(delta)
        by_m[m].append(delta)

    print("Yearly: " + " | ".join(f"{y}: ${sum(v):+.0f}" for y, v in sorted(by_y.items())))
    print("Quarterly:")
    q_items = [f"{q}:${sum(v):+.0f}" for q, v in sorted(by_q.items())]
    for i in range(0, len(q_items), 5):
        print("  " + " | ".join(q_items[i : i + 5]))
    pos_m = sum(1 for v in by_m.values() if sum(v) > 0)
    print(f"Monthly ({pos_m}/{len(by_m)} green):")
    m_items = [f"{m}:${sum(v):+.0f}" for m, v in sorted(by_m.items())]
    for i in range(0, len(m_items), 6):
        print("  " + " | ".join(m_items[i : i + 6]))


def main():
    t0 = time.time()
    top100, k1d_map = load_or_download_top100()
    top5 = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT"]
    syms18 = list(b5.SYMBOLS)
    top35 = top100[:35]
    top50 = top100[:50]

    all_needed = list(dict.fromkeys(top100 + syms18))
    pre = prepare_arrays(k1d_map, all_needed)
    master_open_ts = pre["BTCUSDT"]["t_open"]

    print("\n=== 1. UNIVERSE COMPARISON (5Y CONTINUOUS: 2021-12 -> 2026-12 | $5,000 Start | 0.20% RT Cost) ===")
    r_top5 = sim_tsmom_1d(pre, master_open_ts, top5, "Top-5 Majors (Compound)")
    r_18 = sim_tsmom_1d(pre, master_open_ts, syms18, "TSMOM-18 Core (Compound)")
    r_18_fix = sim_tsmom_1d(pre, master_open_ts, syms18, "TSMOM-18 Core (Fixed $5k)", compound=False)
    r_35 = sim_tsmom_1d(pre, master_open_ts, top35, "Top-35 Liquid (Compound)")
    r_50 = sim_tsmom_1d(pre, master_open_ts, top50, "Top-50 Liquid (Compound)")
    r_100 = sim_tsmom_1d(pre, master_open_ts, top100, "Top-100 Liquid (Compound)")

    print("\n=== 2. IN-SAMPLE vs OUT-OF-SAMPLE & FUNDING STRESS TEST (+0.03%/day on notional) ===")
    for lbl, syms in (("Top-5", top5), ("TSMOM-18", syms18), ("Top-35", top35), ("Top-50", top50), ("Top-100", top100)):
        sim_tsmom_1d(pre, master_open_ts, syms, f"{lbl} [IS  21-24]", ts_start=WARMUP_TS, ts_end=SPLIT_TS)
        sim_tsmom_1d(pre, master_open_ts, syms, f"{lbl} [OOS 24-26]", ts_start=SPLIT_TS, ts_end=10**15)
        sim_tsmom_1d(pre, master_open_ts, syms, f"{lbl} [5Y + Funding 0.03%/d]", funding_per_day=0.0003)

    print_periodic_breakdown("TSMOM-18 Core (Compound)", r_18["daily_eq"])
    print_periodic_breakdown("Top-50 Liquid (Compound)", r_50["daily_eq"])

    print("\n=== 3. PER-COIN BREAKDOWN: TSMOM-18 Core (5Y Compound) ===")
    for sym, (n, w, pnl) in sorted(r_18["per_coin_pnl"].items(), key=lambda x: x[1][2], reverse=True):
        print(f"  {sym:<10}: N={n:>3} | WR={w/max(1,n)*100:>4.1f}% | PnL=${pnl:>+8.2f}")

    print("\n=== 4. PER-COIN TOP-10 & BOTTOM-10: Top-100 Liquid (5Y Compound) ===")
    sorted_100 = sorted(r_100["per_coin_pnl"].items(), key=lambda x: x[1][2], reverse=True)
    pos_coins = sum(1 for _, (_, _, p) in sorted_100 if p > 0)
    print(f"Positive coins: {pos_coins}/{len(sorted_100)} ({pos_coins/max(1,len(sorted_100))*100:.1f}%)")
    print("Top 10:")
    for sym, (n, w, pnl) in sorted_100[:10]:
        print(f"  {sym:<12}: N={n:>3} | WR={w/max(1,n)*100:>4.1f}% | PnL=${pnl:>+8.2f}")
    print("Bottom 10:")
    for sym, (n, w, pnl) in sorted_100[-10:]:
        print(f"  {sym:<12}: N={n:>3} | WR={w/max(1,n)*100:>4.1f}% | PnL=${pnl:>+8.2f}")

    print(f"\nDone in {time.time()-t0:.1f}s.")


if __name__ == "__main__":
    main()
