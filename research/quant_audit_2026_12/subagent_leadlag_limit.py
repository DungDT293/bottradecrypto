"""
Research & Backtest on 5Y Binance Futures 18-Symbol Cache:
  (a) BTC 1H/4H Impulse Lead-Lag (A8 passed IS [PF=1.32, Sh=1.22] -> failed OOS [PF=0.86])
  (b) 4H Trend + Real-Limit Shallow Pullback (0.15%-0.30%, 4h-6h TTL, 0.05% penetration) + ATR Trail (no 24h time-stop)
  (c) High-Beta Altcoin Momentum Rotation on 12H/24H (diff-only rebalance, no churn)

Strict Rules:
  - Reuse backtest_5y.load_or_download()
  - Zero lookahead (close_time <= ts)
  - Market: 0.05% slip + 0.05% taker; Limit: 0.02% maker on fill (lo <= entry*0.9995 / hi >= entry*1.0005), pending occupies slot
  - SL / Trail / Time-stop exit: 0.05% slip + 0.05% taker
  - $5,000 starting capital
  - Strict IS (ts < 2024-07-01 UTC) -> Require PF >= 1.20, N >= 300, Sharpe >= 1.1, MaxDD% <= 28%
  - Only passing IS configs get ONE OOS check (2024-07-01 -> 2026-12)
"""

import bisect
import datetime
import math
import sys
import time
from pathlib import Path

import numpy as np

OLD_SCRATCH = Path(r"C:\Users\Admin\.gemini\antigravity\brain\892fef53-13ba-4f16-b79f-a9e279f40774\scratch")
sys.path.insert(0, str(OLD_SCRATCH))
import backtest_5y as b5

START_CAP = 5000.0
IS_END_MS = int(datetime.datetime(2024, 7, 1, tzinfo=datetime.timezone.utc).timestamp() * 1000)

TAKER_FEE = 0.0005
MAKER_FEE = 0.0002
SLIP = 0.0005
LIMIT_PEN = 0.0005

REQ_PF = 1.20
REQ_N = 300
REQ_SHARPE = 1.10
REQ_MAXDD_PCT = 28.0


def ema_arr(vals, period):
    n = len(vals)
    out = [0.0] * n
    if n == 0:
        return out
    k = 2.0 / (period + 1.0)
    out[0] = vals[0]
    for i in range(1, n):
        out[i] = vals[i] * k + out[i - 1] * (1.0 - k)
    return out


def atr_arr(h, l, c, period=14):
    n = len(c)
    out = [0.0] * n
    if n == 0:
        return out
    trs = [h[0] - l[0]]
    for i in range(1, n):
        trs.append(max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1])))
    out[0] = trs[0]
    for i in range(1, n):
        if i < period:
            out[i] = sum(trs[: i + 1]) / (i + 1)
        else:
            out[i] = (out[i - 1] * (period - 1) + trs[i]) / period
    return out


def rsi_arr(c, period=14):
    n = len(c)
    out = [50.0] * n
    if n <= period:
        return out
    gains = [0.0] * n
    losses = [0.0] * n
    for i in range(1, n):
        d = c[i] - c[i - 1]
        gains[i] = d if d > 0 else 0.0
        losses[i] = -d if d < 0 else 0.0
    ag = sum(gains[1 : period + 1]) / period
    al = sum(losses[1 : period + 1]) / period
    out[period] = 100.0 if al == 0 else 100.0 - 100.0 / (1.0 + ag / al)
    for i in range(period + 1, n):
        ag = (ag * (period - 1) + gains[i]) / period
        al = (al * (period - 1) + losses[i]) / period
        out[i] = 100.0 if al == 0 else 100.0 - 100.0 / (1.0 + ag / al)
    return out


def build_features(idx_1h, idx_4h, idx_1d):
    f1h, f4h, f1d = {}, {}, {}

    for sym, (_, k1) in idx_1h.items():
        t_close = [int(k[6]) for k in k1]
        o = [float(k[1]) for k in k1]
        h = [float(k[2]) for k in k1]
        l = [float(k[3]) for k in k1]
        c = [float(k[4]) for k in k1]
        atr14 = atr_arr(h, l, c, 14)
        e20 = ema_arr(c, 20)
        e50 = ema_arr(c, 50)
        ret48 = [0.0] * len(c)
        ret72 = [0.0] * len(c)
        ret168 = [0.0] * len(c)
        for i in range(1, len(c)):
            if i >= 48:
                ret48[i] = (c[i] - c[i - 48]) / max(1e-12, c[i - 48])
            if i >= 72:
                ret72[i] = (c[i] - c[i - 72]) / max(1e-12, c[i - 72])
            if i >= 168:
                ret168[i] = (c[i] - c[i - 168]) / max(1e-12, c[i - 168])
        f1h[sym] = {
            "t": t_close, "o": o, "h": h, "l": l, "c": c,
            "atr": atr14, "e20": e20, "e50": e50,
            "ret48": ret48, "ret72": ret72, "ret168": ret168,
        }

    for sym, (_, k4) in idx_4h.items():
        t_close = [int(k[6]) for k in k4]
        o = [float(k[1]) for k in k4]
        h = [float(k[2]) for k in k4]
        l = [float(k[3]) for k in k4]
        c = [float(k[4]) for k in k4]
        atr14 = atr_arr(h, l, c, 14)
        e20 = ema_arr(c, 20)
        e50 = ema_arr(c, 50)
        e200 = ema_arr(c, 200)
        rsi14 = rsi_arr(c, 14)
        ret42 = [0.0] * len(c)
        for i in range(42, len(c)):
            ret42[i] = (c[i] - c[i - 42]) / max(1e-12, c[i - 42])
        f4h[sym] = {
            "t": t_close, "o": o, "h": h, "l": l, "c": c,
            "atr": atr14, "e20": e20, "e50": e50, "e200": e200,
            "rsi": rsi14, "ret42": ret42,
        }

    for sym, (_, kd) in idx_1d.items():
        t_close = [int(k[6]) for k in kd]
        c = [float(k[4]) for k in kd]
        e50 = ema_arr(c, 50)
        e200 = ema_arr(c, 200)
        f1d[sym] = {"t": t_close, "c": c, "e50": e50, "e200": e200}

    return f1h, f4h, f1d


def compute_metrics(closed_pnls, hourly_eqs):
    n = len(closed_pnls)
    if n == 0:
        return {"N": 0, "WR": 0.0, "PF": 0.0, "Net": 0.0, "Sharpe": 0.0, "MaxDD_pct": 0.0}
    wins = [p for p in closed_pnls if p > 0]
    losses = [p for p in closed_pnls if p < 0]
    gw = sum(wins)
    gl = abs(sum(losses))
    pf = gw / gl if gl > 0 else (99.9 if gw > 0 else 0.0)
    wr = len(wins) / n * 100.0
    net = hourly_eqs[-1] - START_CAP

    peak = START_CAP
    max_dd_pct = 0.0
    for eq in hourly_eqs:
        if eq > peak:
            peak = eq
        else:
            dd_pct = (peak - eq) / peak * 100.0
            if dd_pct > max_dd_pct:
                max_dd_pct = dd_pct

    daily_eq = [START_CAP] + hourly_eqs[23::24]
    if len(daily_eq) > 2:
        d_rets = [(daily_eq[i] - daily_eq[i - 1]) / max(1.0, daily_eq[i - 1]) for i in range(1, len(daily_eq))]
        arr = np.array(d_rets, dtype=np.float64)
        std = float(np.std(arr, ddof=1))
        sharpe = (float(np.mean(arr)) / std * math.sqrt(365.0)) if std > 1e-12 else 0.0
    else:
        sharpe = 0.0

    return {"N": n, "WR": wr, "PF": pf, "Net": net, "Sharpe": sharpe, "MaxDD_pct": max_dd_pct}


def passes_is(m):
    return (
        m["PF"] >= REQ_PF
        and m["N"] >= REQ_N
        and m["Sharpe"] >= REQ_SHARPE
        and m["MaxDD_pct"] <= REQ_MAXDD_PCT
        and m["Net"] > 0
    )


def simulate_event_strategy(
    data_1h, sim_ts, f1h, f4h, f1d, symbols,
    signal_fn, scan_step_h=4, max_slots=4, risk_usd=50.0,
    entry_mode="limit", pb_pct=0.002, ttl_h=6,
    sl_atr_mult=2.5,
    trail_atr_mult=3.0, trail_activate_r=1.5, be_at_r=None,
    tp1_r=None, tp1_w=0.5,
    time_stop_h=None,
    start_ms=0, end_ms=IS_END_MS,
):
    ts_list = [ts for ts in sim_ts if start_ms <= ts < end_ms]
    scan_set = set(ts_list[::scan_step_h])

    equity = START_CAP
    open_pos = []
    pending = []
    closed_pnls = []
    hourly_eqs = []
    filled_lim = 0
    expired_lim = 0

    for ts in ts_list:
        if pending:
            still_pend = []
            for p in pending:
                p["age_h"] += 1
                bar = data_1h[p["symbol"]].get(ts)
                if bar is None:
                    if p["age_h"] < ttl_h:
                        still_pend.append(p)
                    else:
                        expired_lim += 1
                    continue
                hi, lo = float(bar[2]), float(bar[3])
                side, entry = p["side"], p["entry"]
                filled = (lo <= entry * (1.0 - LIMIT_PEN)) if side == "LONG" else (hi >= entry * (1.0 + LIMIT_PEN))
                if filled:
                    fee = p["notional"] * MAKER_FEE
                    equity -= fee
                    pos = {
                        "symbol": p["symbol"], "side": side, "entry": entry,
                        "sl": p["sl"], "sl_dist": p["sl_dist"],
                        "atr": p["atr"], "risk_usd": p["risk_usd"], "notional": p["notional"],
                        "rem_w": 1.0, "tp1_hit": False,
                        "age_h": 0, "realized": -fee, "max_hi": entry, "min_lo": entry,
                        "be_active": False,
                    }
                    filled_lim += 1
                    if (lo <= pos["sl"]) if side == "LONG" else (hi >= pos["sl"]):
                        sl_ex = pos["sl"] * (1.0 - SLIP) if side == "LONG" else pos["sl"] * (1.0 + SLIP)
                        pnl_r = ((sl_ex - entry) / pos["sl_dist"]) if side == "LONG" else ((entry - sl_ex) / pos["sl_dist"])
                        g = pos["rem_w"] * pos["risk_usd"] * pnl_r - pos["notional"] * pos["rem_w"] * TAKER_FEE
                        pos["realized"] += g
                        equity += g
                        closed_pnls.append(pos["realized"])
                    else:
                        open_pos.append(pos)
                else:
                    if p["age_h"] < ttl_h:
                        still_pend.append(p)
                    else:
                        expired_lim += 1
            pending = still_pend

        still_open = []
        for pos in open_pos:
            pos["age_h"] += 1
            bar = data_1h[pos["symbol"]].get(ts)
            if bar is None:
                still_open.append(pos)
                continue
            hi, lo, cl = float(bar[2]), float(bar[3]), float(bar[4])
            side, entry, sl, sl_dist = pos["side"], pos["entry"], pos["sl"], pos["sl_dist"]
            pos["max_hi"] = max(pos["max_hi"], hi)
            pos["min_lo"] = min(pos["min_lo"], lo)

            if (lo <= sl) if side == "LONG" else (hi >= sl):
                sl_ex = sl * (1.0 - SLIP) if side == "LONG" else sl * (1.0 + SLIP)
                pnl_r = ((sl_ex - entry) / sl_dist) if side == "LONG" else ((entry - sl_ex) / sl_dist)
                g = pos["rem_w"] * pos["risk_usd"] * pnl_r - pos["notional"] * pos["rem_w"] * TAKER_FEE
                pos["realized"] += g
                equity += g
                closed_pnls.append(pos["realized"])
                continue

            if tp1_r is not None and not pos["tp1_hit"]:
                tp_px = entry + sl_dist * tp1_r if side == "LONG" else entry - sl_dist * tp1_r
                if (hi >= tp_px) if side == "LONG" else (lo <= tp_px):
                    w = min(tp1_w, pos["rem_w"])
                    g = w * pos["risk_usd"] * tp1_r - pos["notional"] * w * MAKER_FEE
                    pos["realized"] += g
                    equity += g
                    pos["rem_w"] -= w
                    pos["tp1_hit"] = True
                    if pos["rem_w"] <= 1e-6:
                        closed_pnls.append(pos["realized"])
                        continue

            if be_at_r is not None and not pos["be_active"]:
                fav_r = ((hi - entry) / sl_dist) if side == "LONG" else ((entry - lo) / sl_dist)
                if fav_r >= be_at_r:
                    be_p = entry * (1.0015 if side == "LONG" else 0.9985)
                    if (side == "LONG" and be_p > pos["sl"]) or (side == "SHORT" and be_p < pos["sl"]):
                        pos["sl"] = be_p
                        pos["be_active"] = True

            if trail_atr_mult is not None:
                fav_r = ((pos["max_hi"] - entry) / sl_dist) if side == "LONG" else ((entry - pos["min_lo"]) / sl_dist)
                if fav_r >= trail_activate_r:
                    t_dist = pos["atr"] * trail_atr_mult
                    if side == "LONG":
                        cand = pos["max_hi"] - t_dist
                        if cand > pos["sl"]:
                            pos["sl"] = cand
                    else:
                        cand = pos["min_lo"] + t_dist
                        if cand < pos["sl"]:
                            pos["sl"] = cand

            if time_stop_h is not None and pos["age_h"] >= time_stop_h:
                cl_ex = cl * (1.0 - SLIP) if side == "LONG" else cl * (1.0 + SLIP)
                pnl_r = ((cl_ex - entry) / sl_dist) if side == "LONG" else ((entry - cl_ex) / sl_dist)
                g = pos["rem_w"] * pos["risk_usd"] * pnl_r - pos["notional"] * pos["rem_w"] * TAKER_FEE
                pos["realized"] += g
                equity += g
                closed_pnls.append(pos["realized"])
                continue

            still_open.append(pos)
        open_pos = still_open

        used_slots = len(open_pos) + len(pending)
        if ts in scan_set and used_slots < max_slots:
            active_syms = {p["symbol"] for p in open_pos} | {p["symbol"] for p in pending}
            sigs = signal_fn(ts, f1h, f4h, f1d, symbols)
            for s in sigs:
                if used_slots >= max_slots:
                    break
                sym = s["symbol"]
                if sym in active_syms:
                    continue
                bar = data_1h[sym].get(ts)
                if bar is None:
                    continue
                side = s["side"]
                raw_open = float(bar[1])
                atr_val = s["atr"]
                if atr_val <= 0:
                    continue

                if entry_mode == "market":
                    entry = raw_open * (1.0 + SLIP) if side == "LONG" else raw_open * (1.0 - SLIP)
                    sl_dist = atr_val * sl_atr_mult
                    sl_pct = sl_dist / entry
                    if sl_pct < 0.005 or sl_pct > 0.14:
                        continue
                    sl = entry - sl_dist if side == "LONG" else entry + sl_dist
                    notional = risk_usd / sl_pct
                    fee = notional * TAKER_FEE
                    equity -= fee
                    pos = {
                        "symbol": sym, "side": side, "entry": entry, "sl": sl, "sl_dist": sl_dist,
                        "atr": atr_val, "risk_usd": risk_usd, "notional": notional,
                        "rem_w": 1.0, "tp1_hit": False,
                        "age_h": 0, "realized": -fee, "max_hi": entry, "min_lo": entry,
                        "be_active": False,
                    }
                    hi, lo = float(bar[2]), float(bar[3])
                    if (lo <= sl) if side == "LONG" else (hi >= sl):
                        sl_ex = sl * (1.0 - SLIP) if side == "LONG" else sl * (1.0 + SLIP)
                        pnl_r = ((sl_ex - entry) / sl_dist) if side == "LONG" else ((entry - sl_ex) / sl_dist)
                        g = risk_usd * pnl_r - notional * TAKER_FEE
                        pos["realized"] += g
                        equity += g
                        closed_pnls.append(pos["realized"])
                    else:
                        open_pos.append(pos)
                else:
                    entry = raw_open * (1.0 - pb_pct) if side == "LONG" else raw_open * (1.0 + pb_pct)
                    sl_dist = atr_val * sl_atr_mult
                    sl_pct = sl_dist / entry
                    if sl_pct < 0.005 or sl_pct > 0.14:
                        continue
                    sl = entry - sl_dist if side == "LONG" else entry + sl_dist
                    notional = risk_usd / sl_pct
                    hi, lo = float(bar[2]), float(bar[3])
                    filled = (lo <= entry * (1.0 - LIMIT_PEN)) if side == "LONG" else (hi >= entry * (1.0 + LIMIT_PEN))
                    if filled:
                        fee = notional * MAKER_FEE
                        equity -= fee
                        filled_lim += 1
                        pos = {
                            "symbol": sym, "side": side, "entry": entry, "sl": sl, "sl_dist": sl_dist,
                            "atr": atr_val, "risk_usd": risk_usd, "notional": notional,
                            "rem_w": 1.0, "tp1_hit": False,
                            "age_h": 0, "realized": -fee, "max_hi": entry, "min_lo": entry,
                            "be_active": False,
                        }
                        if (lo <= sl) if side == "LONG" else (hi >= sl):
                            sl_ex = sl * (1.0 - SLIP) if side == "LONG" else sl * (1.0 + SLIP)
                            pnl_r = ((sl_ex - entry) / sl_dist) if side == "LONG" else ((entry - sl_ex) / sl_dist)
                            g = risk_usd * pnl_r - notional * TAKER_FEE
                            pos["realized"] += g
                            equity += g
                            closed_pnls.append(pos["realized"])
                        else:
                            open_pos.append(pos)
                    else:
                        pending.append({
                            "symbol": sym, "side": side, "entry": entry, "sl": sl, "sl_dist": sl_dist,
                            "atr": atr_val, "risk_usd": risk_usd, "notional": notional, "age_h": 0,
                        })
                active_syms.add(sym)
                used_slots += 1

        cur_eq = equity
        for pos in open_pos:
            bar = data_1h[pos["symbol"]].get(ts)
            if bar is not None:
                cl = float(bar[4])
                pnl_r = ((cl - pos["entry"]) / pos["sl_dist"]) if pos["side"] == "LONG" else ((pos["entry"] - cl) / pos["sl_dist"])
                cur_eq += pos["rem_w"] * pos["risk_usd"] * pnl_r
        hourly_eqs.append(cur_eq)

    m = compute_metrics(closed_pnls, hourly_eqs)
    m["filled_lim"] = filled_lim
    m["expired_lim"] = expired_lim
    return m


def make_4h_trend_sig(
    btc_mode="e20_e50",  # "e20_e50", "e50", "none"
    require_slope=False,
    rs_filter=False,
    rsi_min=45.0,
    rsi_max=75.0,
    score_mode="dist",
):
    def sig(ts, f1h, f4h, f1d, symbols):
        b4 = f4h["BTCUSDT"]
        bi4 = bisect.bisect_right(b4["t"], ts) - 1
        if bi4 < 200:
            return []
        if btc_mode == "e20_e50":
            btc_bull = b4["c"][bi4] > b4["e20"][bi4] and b4["e20"][bi4] > b4["e50"][bi4]
            btc_bear = b4["c"][bi4] < b4["e20"][bi4] and b4["e20"][bi4] < b4["e50"][bi4]
        elif btc_mode == "e50":
            btc_bull = b4["c"][bi4] > b4["e50"][bi4]
            btc_bear = b4["c"][bi4] < b4["e50"][bi4]
        else:
            btc_bull = True
            btc_bear = True

        top_rs, bot_rs = set(), set()
        if rs_filter:
            ranked = []
            for sym in symbols:
                if sym == "BTCUSDT":
                    continue
                d4 = f4h[sym]
                i4 = bisect.bisect_right(d4["t"], ts) - 1
                if i4 >= 50 and d4["atr"][i4] > 0:
                    ranked.append((d4["ret42"][i4] / (d4["atr"][i4] / d4["c"][i4]), sym))
            ranked.sort()
            if len(ranked) >= 8:
                k = max(4, len(ranked) // 3)
                top_rs = {s for _, s in ranked[-k:]}
                bot_rs = {s for _, s in ranked[:k]}

        cands = []
        for sym in symbols:
            if sym == "BTCUSDT":
                continue
            d4 = f4h[sym]
            i4 = bisect.bisect_right(d4["t"], ts) - 1
            if i4 < 200:
                continue
            c = d4["c"][i4]
            e20 = d4["e20"][i4]
            e50 = d4["e50"][i4]
            rsi = d4["rsi"][i4]
            atr = d4["atr"][i4]
            if atr <= 0:
                continue
            slope_up = (not require_slope) or (d4["e20"][i4] > d4["e20"][i4 - 1])
            slope_dn = (not require_slope) or (d4["e20"][i4] < d4["e20"][i4 - 1])

            if c > e20 and e20 > e50 and btc_bull and slope_up:
                if (not rs_filter or sym in top_rs) and rsi_min <= rsi <= rsi_max:
                    sc = ((c - e50) / atr) if score_mode == "dist" else rsi
                    cands.append((sc, sym, "LONG", atr))
            elif c < e20 and e20 < e50 and btc_bear and slope_dn:
                if (not rs_filter or sym in bot_rs) and (100.0 - rsi_max) <= rsi <= (100.0 - rsi_min):
                    sc = ((e50 - c) / atr) if score_mode == "dist" else (100.0 - rsi)
                    cands.append((sc, sym, "SHORT", atr))

        cands.sort(reverse=True)
        return [{"symbol": sym, "side": side, "atr": atr} for _, sym, side, atr in cands]
    return sig


def simulate_rotation(
    data_1h, sim_ts, f1h, f4h, f1d, symbols,
    rebal_h=12, lookback_key="ret72", top_k=3, mode="long_only_regime",
    vol_adj=True, total_notional=2500.0, use_limit=False, pb_pct=0.002,
    btc_filter="e50",
    start_ms=0, end_ms=IS_END_MS,
):
    ts_list = [ts for ts in sim_ts if start_ms <= ts < end_ms]
    rebal_set = set(ts_list[::rebal_h])
    alts = [s for s in symbols if s != "BTCUSDT"]

    equity = START_CAP
    positions = {}
    closed_pnls = []
    hourly_eqs = []
    alloc_per_leg = total_notional / (top_k * (2 if mode == "market_neutral" else 1))

    for ts in ts_list:
        if ts in rebal_set:
            b4 = f4h["BTCUSDT"]
            bi4 = bisect.bisect_right(b4["t"], ts) - 1
            targets = {}
            if bi4 >= 200:
                if btc_filter == "e20_e50":
                    btc_bull = b4["c"][bi4] > b4["e20"][bi4] and b4["e20"][bi4] > b4["e50"][bi4]
                    btc_bear = b4["c"][bi4] < b4["e20"][bi4] and b4["e20"][bi4] < b4["e50"][bi4]
                else:
                    btc_bull = b4["c"][bi4] > b4["e50"][bi4]
                    btc_bear = b4["c"][bi4] < b4["e50"][bi4]

                ranked = []
                for sym in alts:
                    d1 = f1h[sym]
                    i1 = bisect.bisect_right(d1["t"], ts) - 1
                    if i1 < 200 or d1["c"][i1] <= 0 or d1["atr"][i1] <= 0:
                        continue
                    mom = d1[lookback_key][i1]
                    if vol_adj:
                        vol = max(0.003, d1["atr"][i1] / d1["c"][i1])
                        mom = mom / vol
                    ranked.append((mom, sym))
                ranked.sort()

                if len(ranked) >= top_k * 2:
                    if mode == "long_only_regime":
                        if btc_bull:
                            for _, sym in ranked[-top_k:]:
                                targets[sym] = "LONG"
                    elif mode == "long_short_regime":
                        if btc_bull:
                            for _, sym in ranked[-top_k:]:
                                targets[sym] = "LONG"
                        elif btc_bear:
                            for _, sym in ranked[:top_k]:
                                targets[sym] = "SHORT"

            for sym in list(positions.keys()):
                pos = positions[sym]
                if targets.get(sym) == pos["side"]:
                    continue
                bar = data_1h[sym].get(ts)
                if bar is None:
                    continue
                raw_open = float(bar[1])
                side = pos["side"]
                exit_px = raw_open * (1.0 - SLIP) if side == "LONG" else raw_open * (1.0 + SLIP)
                ret = ((exit_px - pos["entry"]) / pos["entry"]) if side == "LONG" else ((pos["entry"] - exit_px) / pos["entry"])
                pnl = pos["notional"] * ret - pos["notional"] * TAKER_FEE
                equity += pnl
                closed_pnls.append(pos["entry_fee"] + pnl)
                del positions[sym]

            for sym, side in targets.items():
                if sym in positions:
                    continue
                bar = data_1h[sym].get(ts)
                if bar is None:
                    continue
                raw_open = float(bar[1])
                if use_limit:
                    lim = raw_open * (1.0 - pb_pct) if side == "LONG" else raw_open * (1.0 + pb_pct)
                    hi, lo = float(bar[2]), float(bar[3])
                    filled = (lo <= lim * (1.0 - LIMIT_PEN)) if side == "LONG" else (hi >= lim * (1.0 + LIMIT_PEN))
                    if not filled:
                        continue
                    entry_px = lim
                    fee = alloc_per_leg * MAKER_FEE
                else:
                    entry_px = raw_open * (1.0 + SLIP) if side == "LONG" else raw_open * (1.0 - SLIP)
                    fee = alloc_per_leg * TAKER_FEE
                equity -= fee
                positions[sym] = {"side": side, "entry": entry_px, "notional": alloc_per_leg, "entry_fee": -fee}

        cur_eq = equity
        for sym, pos in positions.items():
            bar = data_1h[sym].get(ts)
            if bar is not None:
                cl = float(bar[4])
                ret = ((cl - pos["entry"]) / pos["entry"]) if pos["side"] == "LONG" else ((pos["entry"] - cl) / pos["entry"])
                cur_eq += pos["notional"] * ret
        hourly_eqs.append(cur_eq)

    return compute_metrics(closed_pnls, hourly_eqs)


def print_row(label, m, extra=""):
    ok = "PASS" if passes_is(m) else "fail"
    print(
        f"{label:<56} | N={m['N']:>4} | WR={m['WR']:>5.1f}% | PF={m['PF']:>4.2f} | "
        f"Sh={m['Sharpe']:>5.2f} | DD={m['MaxDD_pct']:>5.1f}% | Net=${m['Net']:>+8.2f} | [{ok}] {extra}",
        flush=True,
    )


def main():
    t0 = time.time()
    data_1h, idx_1h, idx_4h, idx_2h, idx_1d = b5.load_or_download()
    sim_ts = idx_1h["BTCUSDT"][0][200:]
    f1h, f4h, f1d = build_features(idx_1h, idx_4h, idx_1d)
    print(f"Features built in {time.time()-t0:.1f}s. Running IN-SAMPLE (ts < 2024-07-01 UTC) only...\n", flush=True)

    passing_configs = []

    # ==========================================================================
    # (b) 4H Trend + Real-Limit Shallow Pullback + ATR Trail (no 24h time-stop)
    # ==========================================================================
    print("=== (b) 4H TREND + REAL-LIMIT SHALLOW PULLBACK + ATR TRAIL [IS] ===", flush=True)
    b_configs = [
        ("B1: 4H slots=4 pb=0.25% TTL6h SL2.5 tr3.0(act1.5)", dict(max_slots=4, risk_usd=50.0, pb_pct=0.0025, ttl_h=6, sl_atr_mult=2.5, trail_atr_mult=3.0, trail_activate_r=1.5), make_4h_trend_sig("e20_e50", False, False, 45, 75)),
        ("B2: 4H slots=5 pb=0.25% TTL6h SL2.5 tr3.0(act1.5)", dict(max_slots=5, risk_usd=50.0, pb_pct=0.0025, ttl_h=6, sl_atr_mult=2.5, trail_atr_mult=3.0, trail_activate_r=1.5), make_4h_trend_sig("e20_e50", False, False, 45, 75)),
        ("B3: 4H slots=5 pb=0.30% TTL6h SL2.5 tr3.0(act1.5)", dict(max_slots=5, risk_usd=50.0, pb_pct=0.0030, ttl_h=6, sl_atr_mult=2.5, trail_atr_mult=3.0, trail_activate_r=1.5), make_4h_trend_sig("e20_e50", False, False, 45, 75)),
        ("B4: 4H slots=5 pb=0.20% TTL4h SL2.5 tr3.0(act1.5)", dict(max_slots=5, risk_usd=50.0, pb_pct=0.0020, ttl_h=4, sl_atr_mult=2.5, trail_atr_mult=3.0, trail_activate_r=1.5), make_4h_trend_sig("e20_e50", False, False, 45, 75)),
        ("B5: 4H slots=5 pb=0.15% TTL4h SL2.5 tr3.0(act1.5)", dict(max_slots=5, risk_usd=50.0, pb_pct=0.0015, ttl_h=4, sl_atr_mult=2.5, trail_atr_mult=3.0, trail_activate_r=1.5), make_4h_trend_sig("e20_e50", False, False, 45, 75)),
        ("B6: 4H slots=5 slope pb=0.25% TTL6h SL2.5 tr3.0(1.5)", dict(max_slots=5, risk_usd=50.0, pb_pct=0.0025, ttl_h=6, sl_atr_mult=2.5, trail_atr_mult=3.0, trail_activate_r=1.5), make_4h_trend_sig("e20_e50", True, False, 45, 75)),
        ("B7: 4H slots=5 BTCe50 pb=0.25% TTL6h SL2.5 tr3.0(1.5)", dict(max_slots=5, risk_usd=50.0, pb_pct=0.0025, ttl_h=6, sl_atr_mult=2.5, trail_atr_mult=3.0, trail_activate_r=1.5), make_4h_trend_sig("e50", False, False, 45, 75)),
        ("B8: 4H slots=5 RS pb=0.25% TTL6h SL2.5 tr3.0(1.5)", dict(max_slots=5, risk_usd=50.0, pb_pct=0.0025, ttl_h=6, sl_atr_mult=2.5, trail_atr_mult=3.0, trail_activate_r=1.5), make_4h_trend_sig("e20_e50", False, True, 45, 75)),
        ("B9: 4H slots=5 pb=0.25% TTL6h SL2.5 tr2.5(1.5) BE1.0", dict(max_slots=5, risk_usd=50.0, pb_pct=0.0025, ttl_h=6, sl_atr_mult=2.5, trail_atr_mult=2.5, trail_activate_r=1.5, be_at_r=1.0), make_4h_trend_sig("e20_e50", False, False, 45, 75)),
        ("B10: 4H slots=5 pb=0.25% TTL6h SL2.0 tr3.0(act1.5)", dict(max_slots=5, risk_usd=50.0, pb_pct=0.0025, ttl_h=6, sl_atr_mult=2.0, trail_atr_mult=3.0, trail_activate_r=1.5), make_4h_trend_sig("e20_e50", False, False, 45, 75)),
    ]
    for name, kw, sig in b_configs:
        m = simulate_event_strategy(data_1h, sim_ts, f1h, f4h, f1d, b5.SYMBOLS, sig, scan_step_h=4, entry_mode="limit", **kw)
        extra = f"Fill={m['filled_lim']} Exp={m['expired_lim']}"
        print_row(name, m, extra)
        if passes_is(m):
            passing_configs.append(("event", name, kw, sig))

    # ==========================================================================
    # (c) High-Beta Altcoin Momentum Rotation 12H/24H
    # ==========================================================================
    print("\n=== (c) HIGH-BETA ALTCOIN MOMENTUM ROTATION 12H/24H [IS] ===", flush=True)
    c_configs = [
        ("C1: 12H Top3 ret72 VolAdj LongRegime(e20_e50) $2.5k", dict(rebal_h=12, lookback_key="ret72", top_k=3, mode="long_only_regime", vol_adj=True, total_notional=2500.0, btc_filter="e20_e50")),
        ("C2: 12H Top3 ret48 VolAdj LongRegime(e20_e50) $2.5k", dict(rebal_h=12, lookback_key="ret48", top_k=3, mode="long_only_regime", vol_adj=True, total_notional=2500.0, btc_filter="e20_e50")),
        ("C3: 12H Top3 ret72 VolAdj LongRegime(e20_e50) Lim0.2%", dict(rebal_h=12, lookback_key="ret72", top_k=3, mode="long_only_regime", vol_adj=True, total_notional=2500.0, btc_filter="e20_e50", use_limit=True, pb_pct=0.002)),
        ("C4: 24H Top3 ret72 VolAdj LongRegime(e20_e50) $2.5k", dict(rebal_h=24, lookback_key="ret72", top_k=3, mode="long_only_regime", vol_adj=True, total_notional=2500.0, btc_filter="e20_e50")),
        ("C5: 24H Top3 ret72 VolAdj LongRegime(e20_e50) Lim0.2%", dict(rebal_h=24, lookback_key="ret72", top_k=3, mode="long_only_regime", vol_adj=True, total_notional=2500.0, btc_filter="e20_e50", use_limit=True, pb_pct=0.002)),
        ("C6: 12H Top2 ret72 VolAdj LongRegime(e20_e50) $2.0k", dict(rebal_h=12, lookback_key="ret72", top_k=2, mode="long_only_regime", vol_adj=True, total_notional=2000.0, btc_filter="e20_e50")),
        ("C7: 12H Top3 ret72 VolAdj LS_Regime(e20_e50) $2.5k", dict(rebal_h=12, lookback_key="ret72", top_k=3, mode="long_short_regime", vol_adj=True, total_notional=2500.0, btc_filter="e20_e50")),
        ("C8: 24H Top3 ret72 VolAdj LS_Regime(e20_e50) Lim0.2%", dict(rebal_h=24, lookback_key="ret72", top_k=3, mode="long_short_regime", vol_adj=True, total_notional=2500.0, btc_filter="e20_e50", use_limit=True, pb_pct=0.002)),
    ]
    for name, kw in c_configs:
        m = simulate_rotation(data_1h, sim_ts, f1h, f4h, f1d, b5.SYMBOLS, **kw)
        print_row(name, m)
        if passes_is(m):
            passing_configs.append(("rot", name, kw, None))

    # ==========================================================================
    # ONE OOS CHECK (ONLY FOR PASSING IS CONFIGS)
    # ==========================================================================
    print(f"\n=== OOS CHECK (2024-07-01 -> 2026-12) | Passing IS configs: {len(passing_configs)} ===", flush=True)
    if not passing_configs:
        print("NO CONFIGS PASSED ALL 4 IS GATES (PF>=1.20, N>=300, Sharpe>=1.10, MaxDD%<=28%). OOS NOT RUN.", flush=True)
    else:
        for kind, name, kw, sig in passing_configs:
            if kind == "event":
                m_oos = simulate_event_strategy(
                    data_1h, sim_ts, f1h, f4h, f1d, b5.SYMBOLS, sig,
                    scan_step_h=4, entry_mode="limit", start_ms=IS_END_MS, end_ms=10**15, **kw
                )
            else:
                m_oos = simulate_rotation(
                    data_1h, sim_ts, f1h, f4h, f1d, b5.SYMBOLS,
                    start_ms=IS_END_MS, end_ms=10**15, **kw
                )
            print_row(f"OOS | {name}", m_oos)

    print(f"\nDone in {time.time()-t0:.1f}s.", flush=True)


if __name__ == "__main__":
    main()
