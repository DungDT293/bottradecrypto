"""
In-Sample (2021-11 -> 2024-06) Cheap Diagnostic:
Compare Hybrid vs Control ("All altcoins following BTC 4H trend") at +4h, +24h, +72h, +7d, +14d.
Aggregates returns by calendar day to compute non-overlapping daily t-stats.
"""

import bisect
import datetime
import math
import pickle
import sys
from collections import defaultdict
from pathlib import Path

REPO_ROOT = Path(r"d:\TOOL DUNG CODE\bottradecrypto")
OLD_SCRATCH = Path(r"C:\Users\Admin\.gemini\antigravity\brain\892fef53-13ba-4f16-b79f-a9e279f40774\scratch")
CUR_SCRATCH = Path(r"C:\Users\Admin\.gemini\antigravity\brain\b36a7952-7554-4de1-b206-08e4a3e6f1f3\scratch")
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(OLD_SCRATCH))

import backtest_5y as b5
from services.quantum_ai_engine import calculate_ema

SETUPS_CACHE = CUR_SCRATCH / "cache_setups_fixed_5y.pkl"
IS_END_MS = int(datetime.datetime(2024, 7, 1, tzinfo=datetime.timezone.utc).timestamp() * 1000)

HORIZONS = [("4h", 4), ("24h", 24), ("72h", 72), ("7d", 168), ("14d", 336)]


def t_stat(vals):
    n = len(vals)
    if n < 2:
        return 0.0, 0.0, n
    mu = sum(vals) / n
    var = sum((x - mu) ** 2 for x in vals) / (n - 1)
    se = math.sqrt(var / n) if var > 0 else 1e-12
    return mu, mu / se, n


def main():
    data_1h, idx_1h, idx_4h, _, _ = b5.load_or_download()
    with open(SETUPS_CACHE, "rb") as f:
        setups_by_bar = pickle.load(f)

    sim_ts = idx_1h["BTCUSDT"][0][200:]
    ts_to_idx = {ts: i for i, ts in enumerate(sim_ts)}
    scan_ts = [ts for ts in sim_ts[::4] if ts < IS_END_MS]

    btc_t4, btc_k4 = idx_4h["BTCUSDT"]
    alts = [s for s in b5.SYMBOLS if s != "BTCUSDT"]

    hyb_raw = defaultdict(list)
    ctl_raw = defaultdict(list)
    hyb_daily = defaultdict(lambda: defaultdict(list))
    ctl_daily = defaultdict(lambda: defaultdict(list))

    for ts in scan_ts:
        i0 = ts_to_idx[ts]
        if i0 + 337 >= len(sim_ts):
            continue

        # Causal BTC 4H trend (closed 4H bars <= ts)
        i4 = bisect.bisect_right(btc_t4, ts)
        if i4 < 60:
            continue
        c4 = [float(k[4]) for k in btc_k4[max(0, i4 - 120):i4]]
        e20 = calculate_ema(c4, 20)
        e50 = calculate_ema(c4, 50)
        if c4[-1] > e20 and e20 > e50:
            btc_dir = "LONG"
        elif c4[-1] < e20 and e20 < e50:
            btc_dir = "SHORT"
        else:
            btc_dir = None

        ym_day = datetime.datetime.fromtimestamp(ts / 1000, tz=datetime.timezone.utc).strftime("%Y-%m-%d")

        # Control group: all altcoins in BTC 4H direction (normalized by 3% R = 0.03 * entry for clean comparison, and also raw %)
        if btc_dir is not None:
            for sym in alts:
                b0 = data_1h[sym].get(ts)
                if b0 is None:
                    continue
                px0 = float(b0[1])
                sl_dist_ctl = px0 * 0.035  # typical ~3.5% SL
                for h_lbl, off in HORIZONS:
                    bh = data_1h[sym].get(sim_ts[i0 + off])
                    if bh is not None:
                        pxh = float(bh[4])
                        r = ((pxh - px0) / sl_dist_ctl) if btc_dir == "LONG" else ((px0 - pxh) / sl_dist_ctl)
                        ctl_raw[h_lbl].append(r)
                        ctl_daily[h_lbl][ym_day].append(r)

        # Hybrid signals
        for s in setups_by_bar.get(ts, []):
            if s.get("_engine") != "Hybrid":
                continue
            sym = s["symbol"]
            side = s["direction"]
            b0 = data_1h[sym].get(ts)
            if b0 is None:
                continue
            px0 = float(b0[1])
            sl_dist = abs(s["entry_price"] - s["stop_loss"])
            if sl_dist <= 0:
                continue
            for h_lbl, off in HORIZONS:
                bh = data_1h[sym].get(sim_ts[i0 + off])
                if bh is not None:
                    pxh = float(bh[4])
                    r = ((pxh - px0) / sl_dist) if side == "LONG" else ((px0 - pxh) / sl_dist)
                    hyb_raw[h_lbl].append(r)
                    hyb_daily[h_lbl][ym_day].append(r)

    print("=== IN-SAMPLE (2021-11 -> 2024-06): HYBRID vs BTC-TREND CONTROL ===")
    print(f"Hybrid total signals: {len(hyb_raw['24h'])} | Control total signals: {len(ctl_raw['24h'])}\n")

    print("--- A. Raw Signal Means (in R, NO SL/TP) ---")
    for h_lbl, _ in HORIZONS:
        mh = sum(hyb_raw[h_lbl]) / max(1, len(hyb_raw[h_lbl]))
        mc = sum(ctl_raw[h_lbl]) / max(1, len(ctl_raw[h_lbl]))
        print(f"  +{h_lbl:<3}: Hybrid={mh:>+.4f}R (N={len(hyb_raw[h_lbl]):>5}) | Control={mc:>+.4f}R (N={len(ctl_raw[h_lbl]):>6}) | Diff={mh-mc:>+.4f}R")

    print("\n--- B. Daily-Aggregated Means & t-stats (Non-overlapping calendar days) ---")
    for h_lbl, _ in HORIZONS:
        h_days = {d: sum(v) / len(v) for d, v in hyb_daily[h_lbl].items()}
        c_days = {d: sum(v) / len(v) for d, v in ctl_daily[h_lbl].items()}
        mu_h, t_h, nh = t_stat(list(h_days.values()))
        mu_c, t_c, nc = t_stat(list(c_days.values()))
        common = sorted(set(h_days) & set(c_days))
        diff_vals = [h_days[d] - c_days[d] for d in common]
        mu_d, t_d, nd = t_stat(diff_vals)
        print(
            f"  +{h_lbl:<3}: Hybrid={mu_h:>+.4f}R (t={t_h:>+5.2f}, {nh}d) | "
            f"Control={mu_c:>+.4f}R (t={t_c:>+5.2f}, {nc}d) | "
            f"Paired(H-C)={mu_d:>+.4f}R (t={t_d:>+5.2f}, {nd}d)"
        )

    print("\n--- C. Non-Overlapping Multi-Day Block t-stats (Exact independence for 72h / 7d / 14d) ---")
    for h_lbl, block_days in (("72h", 3), ("7d", 7), ("14d", 14)):
        h_blk = defaultdict(list)
        c_blk = defaultdict(list)
        for d, v in hyb_daily[h_lbl].items():
            dt = datetime.datetime.strptime(d, "%Y-%m-%d").date()
            bid = dt.toordinal() // block_days
            h_blk[bid].extend(v)
        for d, v in ctl_daily[h_lbl].items():
            dt = datetime.datetime.strptime(d, "%Y-%m-%d").date()
            bid = dt.toordinal() // block_days
            c_blk[bid].extend(v)
        h_vals = [sum(v) / len(v) for v in h_blk.values()]
        c_vals = [sum(v) / len(v) for v in c_blk.values()]
        mu_h, t_h, nh = t_stat(h_vals)
        mu_c, t_c, nc = t_stat(c_vals)
        common = sorted(set(h_blk) & set(c_blk))
        diff_vals = [sum(h_blk[b]) / len(h_blk[b]) - sum(c_blk[b]) / len(c_blk[b]) for b in common]
        mu_d, t_d, nd = t_stat(diff_vals)
        print(
            f"  +{h_lbl:<3} ({block_days}d blk): Hybrid={mu_h:>+.4f}R (t={t_h:>+5.2f}, {nh}b) | "
            f"Control={mu_c:>+.4f}R (t={t_c:>+5.2f}, {nc}b) | "
            f"Paired(H-C)={mu_d:>+.4f}R (t={t_d:>+5.2f}, {nd}b)"
        )


if __name__ == "__main__":
    main()
