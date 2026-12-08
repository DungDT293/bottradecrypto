"""
Completely NEW Quantitative Trading Systems (breaking out of Hybrid/Donchian/BTC-4H-EMA box).
Tested on In-Sample (2021-11 -> 2024-06) ONLY first; OOS (2024-07 -> 2026-12) stays untouched.
All simulations use $5,000 fixed capital, realistic fees (0.05% taker + 0.05% slip), zero lookahead.
"""

import bisect
import datetime
import math
import sys
import time
from pathlib import Path

CUR_SCRATCH = Path(r"C:\Users\Admin\.gemini\antigravity\brain\b36a7952-7554-4de1-b206-08e4a3e6f1f3\scratch")
OLD_SCRATCH = Path(r"C:\Users\Admin\.gemini\antigravity\brain\892fef53-13ba-4f16-b79f-a9e279f40774\scratch")
sys.path.insert(0, str(OLD_SCRATCH))
sys.path.insert(0, str(CUR_SCRATCH))

import backtest_5y as b5
from research_real_alpha import IS_END_MS, atr_series, ema_series, run_strategy
from research_trend_v2 import precompute_rich


def print_metrics(label, closed, equity, start_cap, max_dd_usd, risk_usd):
    wins = [t for t in closed if t > 0]
    losses = [t for t in closed if t < 0]
    gw = sum(wins)
    gl = abs(sum(losses))
    pf = gw / gl if gl > 0 else 99.9
    wr = len(wins) / max(1, len(closed)) * 100.0
    net = equity - start_cap
    avg_r = net / risk_usd / max(1, len(closed))
    print(f"{label:<52} | N={len(closed):>4} | WR={wr:>5.1f}% | PF={pf:>4.2f} | AvgR={avg_r:>+.3f}R | Net=${net:>+8.2f} | MaxDD=${max_dd_usd:>7.2f}")


# =====================================================================
# SYSTEM 1: Cross-Sectional Momentum Long/Short Dollar-Neutral Rotation
# =====================================================================
def run_cs_rotation(data_1h, sim_ts, f4, symbols, lookback_4h=42, hold_h=72, top_k=2, start_ms=0, end_ms=IS_END_MS):
    """Every `hold_h`, Long Top-K strongest & Short Bottom-K weakest alts (no BTC, dollar-neutral)."""
    taker_fee, slip = 0.0005, 0.0005
    start_cap = 5000.0
    equity = start_cap
    peak_eq = equity
    max_dd = 0.0
    risk_per_leg = 50.0  # $50 risk/notional-scaled leg -> 2*top_k legs
    leg_notional = 625.0  # $625/leg (~0.5x equity total gross when 4 legs)
    alts = [s for s in symbols if s != "BTCUSDT"]

    ts_list = [ts for ts in sim_ts if start_ms <= ts < end_ms]
    closed = []
    open_legs = []  # (sym, side, entry, notional)

    for idx_b, ts in enumerate(ts_list):
        if idx_b % hold_h == 0:
            # Close existing legs at open of ts (with taker + slip)
            for sym, side, entry, notional in open_legs:
                bar = data_1h[sym].get(ts)
                if bar is None:
                    continue
                raw_px = float(bar[1])
                ex_px = raw_px * (1.0 - slip) if side == "LONG" else raw_px * (1.0 + slip)
                ret = ((ex_px - entry) / entry) if side == "LONG" else ((entry - ex_px) / entry)
                pnl = notional * ret - notional * taker_fee
                equity += pnl
                closed.append(pnl)
            open_legs = []

            # Rank alts by lookback_4h return
            ranked = []
            for sym in alts:
                d = f4[sym]
                i = bisect.bisect_right(d["t"], ts) - 1
                if i < lookback_4h + 2:
                    continue
                r = (d["c"][i] - d["c"][i - lookback_4h]) / max(1e-9, d["c"][i - lookback_4h])
                ranked.append((r, sym))
            ranked.sort()
            if len(ranked) >= top_k * 2 + 2:
                picks = [(sym, "SHORT") for _, sym in ranked[:top_k]] + [(sym, "LONG") for _, sym in ranked[-top_k:]]
                for sym, side in picks:
                    bar = data_1h[sym].get(ts)
                    if bar is None:
                        continue
                    raw_px = float(bar[1])
                    en_px = raw_px * (1.0 + slip) if side == "LONG" else raw_px * (1.0 - slip)
                    equity -= leg_notional * taker_fee
                    open_legs.append((sym, side, en_px, leg_notional))

        # MTM DD
        cur_eq = equity
        for sym, side, entry, notional in open_legs:
            bar = data_1h[sym].get(ts)
            if bar is not None:
                cl = float(bar[4])
                ret = ((cl - entry) / entry) if side == "LONG" else ((entry - cl) / entry)
                cur_eq += notional * ret
        peak_eq = max(peak_eq, cur_eq)
        max_dd = max(max_dd, peak_eq - cur_eq)

    print_metrics(f"S1. CS Long/Short Neutral (LB={lookback_4h*4}h, Hold={hold_h}h)", closed, equity, start_cap, max_dd, 50.0)


# =====================================================================
# SYSTEM 2: Bollinger-Keltner Volatility Squeeze Breakout (No BTC Lock)
# =====================================================================
def sig_bb_squeeze(ts, f4, f1d, symbols, allow_btc=True):
    out = []
    for sym in symbols:
        if not allow_btc and sym == "BTCUSDT":
            continue
        d = f4[sym]
        i = bisect.bisect_right(d["t"], ts) - 1
        if i < 80:
            continue
        c, atr = d["c"][i], d["atr"][i]
        vol_r = d["v"][i] / max(1e-9, d["vma20"][i])
        if c <= 0 or atr <= 0 or vol_r < 1.3:
            continue
        # Compute 20-bar BB width at i-1 and check if it's in bottom 25% of last 60 bars
        widths = []
        for j in range(i - 60, i):
            win = d["c"][j - 19 : j + 1]
            mu = sum(win) / 20.0
            sd = math.sqrt(sum((x - mu) ** 2 for x in win) / 20.0)
            widths.append((4.0 * sd) / max(1e-9, mu))
        prev_w = widths[-1]
        pct25 = sorted(widths)[int(len(widths) * 0.25)]
        if prev_w > pct25:
            continue
        # Breakout out of 20-bar BB
        win_now = d["c"][i - 19 : i + 1]
        mu_n = sum(win_now) / 20.0
        sd_n = math.sqrt(sum((x - mu_n) ** 2 for x in win_now) / 20.0)
        up_b, lo_b = mu_n + 2.0 * sd_n, mu_n - 2.0 * sd_n
        sl_pct = min(0.07, max(0.02, (2.0 * atr) / c))
        if c > up_b and d["c"][i - 1] <= up_b:
            out.append({"symbol": sym, "side": "LONG", "sl_dist_pct": sl_pct, "atr_4h": atr, "score": vol_r})
        elif c < lo_b and d["c"][i - 1] >= lo_b:
            out.append({"symbol": sym, "side": "SHORT", "sl_dist_pct": sl_pct, "atr_4h": atr, "score": vol_r})
    out.sort(key=lambda x: x["score"], reverse=True)
    return out


# =====================================================================
# SYSTEM 3: Independent Per-Coin SuperTrend (4H, Mult=3.0, No BTC Lock)
# =====================================================================
def compute_supertrend(f4, mult=3.0):
    st_map = {}
    for sym, d in f4.items():
        h, l, c, atr = d["h"], d["l"], d["c"], d["atr"]
        n = len(c)
        dir_arr = [1] * n
        up_b = [0.0] * n
        dn_b = [0.0] * n
        for i in range(1, n):
            hl2 = 0.5 * (h[i] + l[i])
            ub = hl2 + mult * atr[i]
            lb = hl2 - mult * atr[i]
            up_b[i] = ub if (ub < up_b[i - 1] or c[i - 1] > up_b[i - 1]) else up_b[i - 1]
            dn_b[i] = lb if (lb > dn_b[i - 1] or c[i - 1] < dn_b[i - 1]) else dn_b[i - 1]
            if dir_arr[i - 1] == 1:
                dir_arr[i] = -1 if c[i] < dn_b[i] else 1
            else:
                dir_arr[i] = 1 if c[i] > up_b[i] else -1
        st_map[sym] = dir_arr
    return st_map


def sig_supertrend(ts, f4, f1d, symbols, st_map, allow_btc=True):
    out = []
    for sym in symbols:
        if not allow_btc and sym == "BTCUSDT":
            continue
        d = f4[sym]
        i = bisect.bisect_right(d["t"], ts) - 1
        if i < 60:
            continue
        st = st_map[sym]
        if st[i] != st[i - 1]:
            c, atr = d["c"][i], d["atr"][i]
            if c <= 0 or atr <= 0:
                continue
            sl_pct = min(0.08, max(0.025, (2.5 * atr) / c))
            side = "LONG" if st[i] == 1 else "SHORT"
            out.append({"symbol": sym, "side": side, "sl_dist_pct": sl_pct, "atr_4h": atr, "score": abs(d["ret7"][i])})
    out.sort(key=lambda x: x["score"], reverse=True)
    return out


# =====================================================================
# SYSTEM 4: BTC-Relative Excess Return Mean-Reversion (Fade 2.5-sigma)
# =====================================================================
def sig_btc_relative_mr(ts, f4, f1d, symbols, lb_4h=6, z_thresh=2.2):
    bd = f4["BTCUSDT"]
    ib = bisect.bisect_right(bd["t"], ts) - 1
    if ib < lb_4h + 2:
        return []
    btc_r = (bd["c"][ib] - bd["c"][ib - lb_4h]) / max(1e-9, bd["c"][ib - lb_4h])
    excess = []
    for sym in symbols:
        if sym == "BTCUSDT":
            continue
        d = f4[sym]
        i = bisect.bisect_right(d["t"], ts) - 1
        if i < 60:
            continue
        r = (d["c"][i] - d["c"][i - lb_4h]) / max(1e-9, d["c"][i - lb_4h])
        excess.append((r - btc_r, sym, i))
    if len(excess) < 10:
        return []
    vals = [x[0] for x in excess]
    mu = sum(vals) / len(vals)
    sd = math.sqrt(sum((v - mu) ** 2 for v in vals) / len(vals))
    if sd <= 1e-6:
        return []
    out = []
    for ex, sym, i in excess:
        z = (ex - mu) / sd
        d = f4[sym]
        c, atr = d["c"][i], d["atr"][i]
        if c <= 0 or atr <= 0:
            continue
        sl_pct = min(0.06, max(0.02, (2.0 * atr) / c))
        if z >= z_thresh:
            out.append({"symbol": sym, "side": "SHORT", "sl_dist_pct": sl_pct, "atr_4h": atr, "score": z})
        elif z <= -z_thresh:
            out.append({"symbol": sym, "side": "LONG", "sl_dist_pct": sl_pct, "atr_4h": atr, "score": -z})
    out.sort(key=lambda x: x["score"], reverse=True)
    return out


# =====================================================================
# SYSTEM 5: Top-5 Majors Only (BTC, ETH, SOL, BNB, XRP) 1D Trend
# =====================================================================
def sig_top5_majors_trend(ts, f4, f1d, symbols):
    majors = {"BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT"}
    out = []
    for sym in symbols:
        if sym not in majors:
            continue
        d1 = f1d[sym]
        id1 = bisect.bisect_right(d1["t"], ts) - 1
        d4 = f4[sym]
        i4 = bisect.bisect_right(d4["t"], ts) - 1
        if id1 < 55 or i4 < 60:
            continue
        c = d4["c"][i4]
        atr1d = d1["atr"][id1]
        if c <= 0 or atr1d <= 0:
            continue
        hi20 = max(d1["h"][id1 - 20 : id1])
        lo20 = min(d1["l"][id1 - 20 : id1])
        sl_pct = min(0.10, max(0.03, (2.0 * atr1d) / c))
        if d1["c"][id1] > hi20 and d1["e20"][id1] > d1["e50"][id1]:
            out.append({"symbol": sym, "side": "LONG", "sl_dist_pct": sl_pct, "atr_4h": atr1d * 0.5, "score": d4["ret14"][i4]})
        elif d1["c"][id1] < lo20 and d1["e20"][id1] < d1["e50"][id1]:
            out.append({"symbol": sym, "side": "SHORT", "sl_dist_pct": sl_pct, "atr_4h": atr1d * 0.5, "score": -d4["ret14"][i4]})
    out.sort(key=lambda x: x["score"], reverse=True)
    return out


def main():
    t0 = time.time()
    data_1h, idx_1h, idx_4h, _, idx_1d = b5.load_or_download()
    sim_ts = idx_1h["BTCUSDT"][0][200:]
    f4, f1d = precompute_rich(idx_4h, idx_1d)
    st_map = compute_supertrend(f4, mult=3.0)

    print("=== IN-SAMPLE (2021-11 -> 2024-06): 5 COMPLETELY NEW SYSTEMS ($5,000 Fixed) ===\n")

    # System 1: Cross-Sectional L/S Neutral
    run_cs_rotation(data_1h, sim_ts, f4, b5.SYMBOLS, lookback_4h=42, hold_h=72, top_k=2)
    run_cs_rotation(data_1h, sim_ts, f4, b5.SYMBOLS, lookback_4h=84, hold_h=168, top_k=2)

    # System 2: BB Squeeze Breakout
    run_strategy(data_1h, sim_ts, f4, f1d, b5.SYMBOLS, "S2. BB-Keltner Squeeze Breakout (Trail 3.0 ATR)",
                 sig_bb_squeeze, max_slots=3, risk_usd=50.0, tp1_r=None, trail_atr_mult=3.0, breakeven_at_r=None)

    # System 3: Independent SuperTrend (No BTC Lock)
    run_strategy(data_1h, sim_ts, f4, f1d, b5.SYMBOLS, "S3. Per-Coin SuperTrend 4H (No BTC Lock, Trail 3.0)",
                 lambda ts, a, b, s: sig_supertrend(ts, a, b, s, st_map, True),
                 max_slots=3, risk_usd=50.0, tp1_r=None, trail_atr_mult=3.0, breakeven_at_r=None)

    # System 4: BTC-Relative Statistical Mean-Reversion
    run_strategy(data_1h, sim_ts, f4, f1d, b5.SYMBOLS, "S4. BTC-Relative Z-Score Fade (TP 1.5R, TS 48h)",
                 sig_btc_relative_mr, max_slots=3, risk_usd=50.0, tp1_r=1.5, tp1_w=1.0, time_stop_h=48)

    # System 5: Top-5 Majors 1D Trend
    run_strategy(data_1h, sim_ts, f4, f1d, b5.SYMBOLS, "S5. Top-5 Majors 1D Donchian20 + Trail",
                 sig_top5_majors_trend, max_slots=3, risk_usd=50.0, tp1_r=None, trail_atr_mult=3.5, breakeven_at_r=None)

    print(f"\nDone in {time.time()-t0:.1f}s.")


if __name__ == "__main__":
    main()
