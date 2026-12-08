"""
Higher-Sharpe 1H/4H Breakout & Volatility-Expansion Strategies Backtest
=======================================================================
Strict Rules:
1. Reuses cache_5y_18syms.pkl via backtest_5y.load_or_download().
2. Zero lookahead (close_time <= ts), Market execution at 1H `open` with
   0.05% slippage + 0.05% taker fee on entry and exit (0.20% round-trip).
3. Fixed $5,000 starting capital (test both Fixed and Compounding).
4. Strict IS/OOS split:
   - IS : 2021-12-20 00:00 UTC <= ts < 2024-07-01 00:00 UTC
   - IS Gate: PF >= 1.20, N >= 300, Sharpe >= 1.10, MaxDD% <= 28.0%
   - OOS: 2024-07-01 00:00 UTC <= ts < 2026-12-01 01:00 UTC (run ONCE only for IS passers)
"""

import datetime
import math
import sys
import time
from pathlib import Path

import numpy as np

SCRATCH_ORIG = Path(r"C:\Users\Admin\.gemini\antigravity\brain\892fef53-13ba-4f16-b79f-a9e279f40774\scratch")
sys.path.insert(0, str(SCRATCH_ORIG))

import backtest_5y  # noqa: E402

SYMBOLS_18 = backtest_5y.SYMBOLS
START_CAPITAL = 5000.0
SLIPPAGE = 0.0005   # 0.05%
TAKER_FEE = 0.0005  # 0.05%

IS_START_TS = int(datetime.datetime(2021, 12, 20, 0, 0, tzinfo=datetime.timezone.utc).timestamp() * 1000)
SPLIT_TS = int(datetime.datetime(2024, 7, 1, 0, 0, tzinfo=datetime.timezone.utc).timestamp() * 1000)
OOS_END_TS = int(datetime.datetime(2026, 12, 1, 1, 0, tzinfo=datetime.timezone.utc).timestamp() * 1000)


def ema_series(arr: np.ndarray, span: int) -> np.ndarray:
    alpha = 2.0 / (span + 1.0)
    out = np.empty_like(arr, dtype=np.float64)
    out[0] = arr[0]
    for i in range(1, len(arr)):
        out[i] = alpha * arr[i] + (1.0 - alpha) * out[i - 1]
    return out


def wilder_atr(high: np.ndarray, low: np.ndarray, close: np.ndarray, span: int) -> np.ndarray:
    tr = np.empty_like(close, dtype=np.float64)
    tr[0] = high[0] - low[0]
    prev_c = close[:-1]
    tr[1:] = np.maximum(
        high[1:] - low[1:],
        np.maximum(np.abs(high[1:] - prev_c), np.abs(low[1:] - prev_c)),
    )
    alpha = 1.0 / span
    out = np.empty_like(close, dtype=np.float64)
    out[0] = tr[0]
    for i in range(1, len(tr)):
        out[i] = alpha * tr[i] + (1.0 - alpha) * out[i - 1]
    return out


def rolling_mean(arr: np.ndarray, window: int) -> np.ndarray:
    out = np.full_like(arr, np.nan, dtype=np.float64)
    if len(arr) < window:
        return out
    cs = np.cumsum(arr, dtype=np.float64)
    cs[window:] = cs[window:] - cs[:-window]
    out[window - 1:] = cs[window - 1:] / window
    return out


def rolling_max(arr: np.ndarray, window: int) -> np.ndarray:
    out = np.full_like(arr, np.nan, dtype=np.float64)
    if len(arr) < window:
        return out
    for i in range(window - 1, len(arr)):
        out[i] = np.max(arr[i - window + 1:i + 1])
    return out


def rolling_min(arr: np.ndarray, window: int) -> np.ndarray:
    out = np.full_like(arr, np.nan, dtype=np.float64)
    if len(arr) < window:
        return out
    for i in range(window - 1, len(arr)):
        out[i] = np.min(arr[i - window + 1:i + 1])
    return out


def realized_vol(close: np.ndarray, window: int, ann_factor: float) -> np.ndarray:
    log_ret = np.zeros_like(close, dtype=np.float64)
    log_ret[1:] = np.log(np.maximum(close[1:], 1e-12) / np.maximum(close[:-1], 1e-12))
    out = np.full_like(close, np.nan, dtype=np.float64)
    sq = log_ret * log_ret
    c1 = np.cumsum(log_ret)
    c2 = np.cumsum(sq)
    if len(close) <= window:
        return out
    s1 = c1[window:] - c1[:-window]
    s2 = c2[window:] - c2[:-window]
    var = (s2 - (s1 * s1) / window) / max(window - 1, 1)
    out[window:] = np.sqrt(np.maximum(var, 0.0)) * math.sqrt(ann_factor)
    return out


def prepare_data():
    _, idx_1h, idx_4h, _, _ = backtest_5y.load_or_download()
    master_ts = np.array(idx_1h["BTCUSDT"][0], dtype=np.int64)

    sym_data = {}
    for sym in SYMBOLS_18:
        k1 = idx_1h[sym][1]
        t1_open = np.array([int(k[0]) for k in k1], dtype=np.int64)
        t1_close = np.array([int(k[6]) for k in k1], dtype=np.int64)
        o1 = np.array([float(k[1]) for k in k1], dtype=np.float64)
        h1 = np.array([float(k[2]) for k in k1], dtype=np.float64)
        l1 = np.array([float(k[3]) for k in k1], dtype=np.float64)
        c1 = np.array([float(k[4]) for k in k1], dtype=np.float64)
        v1 = np.array([float(k[5]) for k in k1], dtype=np.float64)

        idx_at_master = np.searchsorted(t1_open, master_ts)
        valid_open = (idx_at_master < len(t1_open))
        idx_at_master_safe = np.where(valid_open, idx_at_master, 0)
        match_mask = valid_open & (t1_open[idx_at_master_safe] == master_ts)
        m_o1 = np.where(match_mask, o1[idx_at_master_safe], np.nan)
        m_c1 = np.where(match_mask, c1[idx_at_master_safe], np.nan)
        m_1h_closed = np.searchsorted(t1_close, master_ts, side="right") - 1

        k4 = idx_4h[sym][1]
        t4_close = np.array([int(k[6]) for k in k4], dtype=np.int64)
        o4 = np.array([float(k[1]) for k in k4], dtype=np.float64)
        h4 = np.array([float(k[2]) for k in k4], dtype=np.float64)
        l4 = np.array([float(k[3]) for k in k4], dtype=np.float64)
        c4 = np.array([float(k[4]) for k in k4], dtype=np.float64)
        v4 = np.array([float(k[5]) for k in k4], dtype=np.float64)
        m_4h_closed = np.searchsorted(t4_close, master_ts, side="right") - 1

        sym_data[sym] = {
            "m_o1": m_o1.tolist(),
            "m_c1": m_c1.tolist(),
            "m_1h_closed": m_1h_closed.tolist(),
            "m_4h_closed": m_4h_closed.tolist(),
            "o1": o1, "h1": h1, "l1": l1, "c1": c1, "v1": v1,
            "o4": o4, "h4": h4, "l4": l4, "c4": c4, "v4": v4,
        }

    for sym, d in sym_data.items():
        d["atr1h_14"] = wilder_atr(d["h1"], d["l1"], d["c1"], 14)
        d["atr1h_20"] = wilder_atr(d["h1"], d["l1"], d["c1"], 20)
        d["ema1h_20"] = ema_series(d["c1"], 20)
        d["ema1h_50"] = ema_series(d["c1"], 50)
        d["ema1h_200"] = ema_series(d["c1"], 200)
        d["vol1h_ma20"] = rolling_mean(d["v1"], 20)
        d["hi1h_12"] = rolling_max(d["h1"], 12)
        d["lo1h_12"] = rolling_min(d["l1"], 12)
        d["hi1h_24"] = rolling_max(d["h1"], 24)
        d["lo1h_24"] = rolling_min(d["l1"], 24)
        d["rvol1h_168"] = realized_vol(d["c1"], 168, 8760.0)

        d["atr4h_14"] = wilder_atr(d["h4"], d["l4"], d["c4"], 14)
        d["atr4h_20"] = wilder_atr(d["h4"], d["l4"], d["c4"], 20)
        d["ema4h_10"] = ema_series(d["c4"], 10)
        d["ema4h_20"] = ema_series(d["c4"], 20)
        d["ema4h_30"] = ema_series(d["c4"], 30)
        d["ema4h_100"] = ema_series(d["c4"], 100)
        d["rvol4h_90"] = realized_vol(d["c4"], 90, 2190.0)

        c4 = d["c4"]
        for lb in (12, 24, 42, 84):
            ret = np.full_like(c4, np.nan, dtype=np.float64)
            if len(c4) > lb:
                ret[lb:] = (c4[lb:] / np.maximum(c4[:-lb], 1e-12)) - 1.0
            d[f"ret4h_{lb}"] = ret

    return master_ts, sym_data


def run_sim(
    master_ts: np.ndarray,
    sym_data: dict,
    symbols: list,
    strategy_fn,
    ts_start: int,
    ts_end: int,
    eval_every_hours: int = 1,
    compound: bool = True,
    max_gross_leverage: float = 1.25,
):
    mask_indices = np.where((master_ts >= ts_start) & (master_ts < ts_end))[0].tolist()
    equity = START_CAPITAL
    peak_mtm = START_CAPITAL
    max_dd = 0.0
    max_dd_pct = 0.0

    positions = {}
    closed_trades = []
    hourly_mtm = [0.0] * len(mask_indices)
    m_ts_list = master_ts.tolist()
    isnan = math.isnan

    for step_i, m_idx in enumerate(mask_indices):
        ts_int = m_ts_list[m_idx]
        sizing_eq = equity if compound else START_CAPITAL

        if step_i % eval_every_hours == 0:
            desired = {}
            total_req_notional = 0.0
            for sym in symbols:
                o_px = sym_data[sym]["m_o1"][m_idx]
                if isnan(o_px):
                    continue
                cur = positions.get(sym)
                des_side, req_not, new_state = strategy_fn(sym, m_idx, cur, sizing_eq)
                if des_side != 0 and req_not > 0.0:
                    desired[sym] = (des_side, req_not, new_state)
                    total_req_notional += req_not
                else:
                    desired[sym] = (0, 0.0, new_state)

            cap_notional = sizing_eq * max_gross_leverage
            scale = (cap_notional / total_req_notional) if (total_req_notional > cap_notional and total_req_notional > 0.0) else 1.0

            for sym, (des_side, req_not, new_state) in desired.items():
                des_not = req_not * scale
                o_px = sym_data[sym]["m_o1"][m_idx]
                cur = positions.get(sym)

                if cur is not None:
                    cur_side = cur["side"]
                    if des_side != cur_side:
                        exit_px = o_px * (1.0 - SLIPPAGE) if cur_side == 1 else o_px * (1.0 + SLIPPAGE)
                        gross_pnl = cur["qty"] * (exit_px - cur["entry_px"]) * cur_side
                        exit_fee = (cur["qty"] * exit_px) * TAKER_FEE
                        net_delta = gross_pnl - exit_fee
                        equity += net_delta
                        closed_trades.append(net_delta - cur["entry_fee"])
                        del positions[sym]
                        cur = None
                    elif new_state is not None:
                        cur["state"] = new_state

                if cur is None and des_side != 0 and des_not >= 10.0 and equity > 50.0:
                    entry_px = o_px * (1.0 + SLIPPAGE) if des_side == 1 else o_px * (1.0 - SLIPPAGE)
                    qty = des_not / entry_px
                    entry_fee = des_not * TAKER_FEE
                    equity -= entry_fee
                    positions[sym] = {
                        "side": des_side,
                        "qty": qty,
                        "entry_px": entry_px,
                        "entry_fee": entry_fee,
                        "state": new_state if new_state is not None else {},
                    }

        unrealized = 0.0
        for sym, pos in positions.items():
            c_px = sym_data[sym]["m_c1"][m_idx]
            if not isnan(c_px):
                unrealized += pos["qty"] * (c_px - pos["entry_px"]) * pos["side"]
        mtm = equity + unrealized
        if mtm > peak_mtm:
            peak_mtm = mtm
        dd = peak_mtm - mtm
        if dd > max_dd:
            max_dd = dd
            dd_pct = (dd / peak_mtm * 100.0) if peak_mtm > 0 else 0.0
            if dd_pct > max_dd_pct:
                max_dd_pct = dd_pct
        hourly_mtm[step_i] = mtm

    final_m_idx = mask_indices[-1]
    for sym, pos in list(positions.items()):
        c_px = sym_data[sym]["m_c1"][final_m_idx]
        if not isnan(c_px):
            exit_px = c_px * (1.0 - SLIPPAGE) if pos["side"] == 1 else c_px * (1.0 + SLIPPAGE)
            gross_pnl = pos["qty"] * (exit_px - pos["entry_px"]) * pos["side"]
            exit_fee = (pos["qty"] * exit_px) * TAKER_FEE
            net_delta = gross_pnl - exit_fee
            equity += net_delta
            closed_trades.append(net_delta - pos["entry_fee"])

    n_trades = len(closed_trades)
    wins = [p for p in closed_trades if p > 0]
    losses = [p for p in closed_trades if p < 0]
    gross_win = sum(wins)
    gross_loss = abs(sum(losses))
    pf = (gross_win / gross_loss) if gross_loss > 0 else (99.9 if gross_win > 0 else 0.0)
    wr = (len(wins) / n_trades * 100.0) if n_trades > 0 else 0.0
    net_usd = equity - START_CAPITAL
    net_pct = net_usd / START_CAPITAL * 100.0

    daily_eq = np.array(hourly_mtm[::24], dtype=np.float64)
    if len(daily_eq) > 2:
        d_ret = np.diff(daily_eq) / np.maximum(daily_eq[:-1], 1e-9)
        sd = np.std(d_ret, ddof=1)
        sharpe = (np.mean(d_ret) / sd * math.sqrt(365.0)) if sd > 0 else 0.0
    else:
        sharpe = 0.0

    return {
        "N": n_trades,
        "WR": wr,
        "PF": pf,
        "Net": net_usd,
        "NetPct": net_pct,
        "MaxDD": max_dd,
        "MaxDDPct": max_dd_pct,
        "Sharpe": sharpe,
        "FinalEq": equity,
    }


# ==============================================================================
# STRATEGY FAMILY (A): Keltner 4H & 1H Volatility-Expansion Breakout
# ==============================================================================
def make_keltner_strategy(
    sym_data: dict,
    tf: str,
    kc_mult: float,
    exit_mode: str,
    trail_mult: float,
    target_ann_vol: float,
    n_slots: float = 12.0,
    both_sides: bool = True,
):
    def fn(sym, m_idx, cur, sizing_eq):
        d = sym_data[sym]
        if tf == "4h":
            j = d["m_4h_closed"][m_idx]
            if j < 55:
                return 0, 0.0, None
            c = float(d["c4"][j])
            h = float(d["h4"][j])
            l = float(d["l4"][j])
            mid = float(d["ema4h_20"][j])
            atr = float(d["atr4h_20"][j])
            ann_vol = float(d["rvol4h_90"][j])
        else:
            j = d["m_1h_closed"][m_idx]
            if j < 205:
                return 0, 0.0, None
            c = float(d["c1"][j])
            h = float(d["h1"][j])
            l = float(d["l1"][j])
            mid = float(d["ema1h_20"][j])
            atr = float(d["atr1h_20"][j])
            ann_vol = float(d["rvol1h_168"][j])

        if math.isnan(ann_vol) or ann_vol < 0.15 or math.isnan(atr) or atr <= 0:
            return 0, 0.0, None

        upper = mid + kc_mult * atr
        lower = mid - kc_mult * atr

        weight = min((target_ann_vol / max(ann_vol, 0.25)) / n_slots, 0.25)
        notional = sizing_eq * weight

        if cur is not None:
            side = cur["side"]
            st = dict(cur["state"])
            if exit_mode == "opp_band":
                if side == 1 and c < lower:
                    return (-1 if both_sides else 0), notional, {"peak": l if both_sides else c}
                if side == -1 and c > upper:
                    return 1, notional, {"peak": h}
                return side, notional, None
            elif exit_mode == "atr_trail":
                if side == 1:
                    pk = max(st.get("peak", h), h)
                    if c < pk - trail_mult * atr:
                        return 0, 0.0, None
                    st["peak"] = pk
                    return 1, notional, st
                else:
                    tr = min(st.get("peak", l), l)
                    if c > tr + trail_mult * atr:
                        return 0, 0.0, None
                    st["peak"] = tr
                    return -1, notional, st

        if c > upper:
            return 1, notional, {"peak": h}
        if both_sides and c < lower:
            return -1, notional, {"peak": l}
        return 0, 0.0, None

    return fn


# ==============================================================================
# STRATEGY FAMILY (B): 12H/24H Range Breakout + Volume Surge + Chandelier Trail
# ==============================================================================
def make_range_vol_strategy(
    sym_data: dict,
    lookback_h: int,
    vol_mult: float,
    trail_mult: float,
    target_ann_vol: float,
    n_slots: float = 12.0,
    both_sides: bool = True,
    trend_filter: bool = True,
):
    hi_key = f"hi1h_{lookback_h}"
    lo_key = f"lo1h_{lookback_h}"

    def fn(sym, m_idx, cur, sizing_eq):
        d = sym_data[sym]
        j = d["m_1h_closed"][m_idx]
        if j < max(205, lookback_h + 2):
            return 0, 0.0, None

        c = float(d["c1"][j])
        h = float(d["h1"][j])
        l = float(d["l1"][j])
        v = float(d["v1"][j])
        v_ma = float(d["vol1h_ma20"][j - 1])
        prev_hi = float(d[hi_key][j - 1])
        prev_lo = float(d[lo_key][j - 1])
        atr = float(d["atr1h_14"][j])
        ema200 = float(d["ema1h_200"][j])
        ann_vol = float(d["rvol1h_168"][j])

        if any(math.isnan(x) for x in (v_ma, prev_hi, prev_lo, atr, ann_vol)) or atr <= 0 or v_ma <= 0:
            return 0, 0.0, None

        weight = min((target_ann_vol / max(ann_vol, 0.25)) / n_slots, 0.25)
        notional = sizing_eq * weight

        if cur is not None:
            side = cur["side"]
            st = dict(cur["state"])
            if side == 1:
                pk = max(st.get("peak", h), h)
                if c < pk - trail_mult * atr:
                    return 0, 0.0, None
                st["peak"] = pk
                return 1, notional, st
            else:
                tr = min(st.get("peak", l), l)
                if c > tr + trail_mult * atr:
                    return 0, 0.0, None
                st["peak"] = tr
                return -1, notional, st

        if v <= vol_mult * v_ma:
            return 0, 0.0, None

        long_ok = (c > prev_hi) and (not trend_filter or c > ema200)
        short_ok = both_sides and (c < prev_lo) and (not trend_filter or c < ema200)
        if long_ok:
            return 1, notional, {"peak": h}
        if short_ok:
            return -1, notional, {"peak": l}
        return 0, 0.0, None

    return fn


# ==============================================================================
# STRATEGY FAMILY (C): Dual-Momentum 4H (Asset > 0 AND > BTC or EMA alignment)
# ==============================================================================
def make_dual_mom_4h_strategy(
    sym_data: dict,
    lb_4h: int,
    mode: str,
    target_ann_vol: float,
    n_slots: float = 12.0,
    both_sides: bool = False,
):
    ret_key = f"ret4h_{lb_4h}"
    btc_d = sym_data["BTCUSDT"]

    def fn(sym, m_idx, cur, sizing_eq):
        d = sym_data[sym]
        j = d["m_4h_closed"][m_idx]
        jb = btc_d["m_4h_closed"][m_idx]
        if j < max(105, lb_4h + 2) or jb < max(105, lb_4h + 2):
            return 0, 0.0, None

        r_sym = float(d[ret_key][j])
        r_btc = float(btc_d[ret_key][jb])
        c = float(d["c4"][j])
        e10 = float(d["ema4h_10"][j])
        e30 = float(d["ema4h_30"][j])
        e100 = float(d["ema4h_100"][j])
        ann_vol = float(d["rvol4h_90"][j])

        if any(math.isnan(x) for x in (r_sym, r_btc, ann_vol)):
            return 0, 0.0, None

        weight = min((target_ann_vol / max(ann_vol, 0.25)) / n_slots, 0.25)
        notional = sizing_eq * weight

        if mode == "btc_rel":
            long_sig = (r_sym > 0.0) and (r_sym >= r_btc if sym != "BTCUSDT" else True)
            short_sig = both_sides and (r_sym < 0.0) and (r_sym <= r_btc if sym != "BTCUSDT" else True)
        elif mode == "ema_align":
            long_sig = (r_sym > 0.0) and (c > e10 > e30 > e100)
            short_sig = both_sides and (r_sym < 0.0) and (c < e10 < e30 < e100)
        else:
            long_sig = (r_sym > 0.0) and (r_sym >= r_btc if sym != "BTCUSDT" else True) and (e10 > e30)
            short_sig = both_sides and (r_sym < 0.0) and (r_sym <= r_btc if sym != "BTCUSDT" else True) and (e10 < e30)

        if long_sig:
            return 1, notional, None
        if short_sig:
            return -1, notional, None
        return 0, 0.0, None

    return fn


def fmt_row(label: str, mode: str, r: dict) -> str:
    return (
        f"{label:<46} | {mode:<5} | N={r['N']:>4d} | WR={r['WR']:>5.1f}% | "
        f"PF={r['PF']:>5.2f} | Sharpe={r['Sharpe']:>5.2f} | "
        f"MaxDD={r['MaxDDPct']:>5.1f}% (${r['MaxDD']:>7.0f}) | "
        f"Net=${r['Net']:>+9.0f} ({r['NetPct']:>+6.1f}%)"
    )


def passes_is_gate(r: dict) -> bool:
    return (
        r["PF"] >= 1.20
        and r["N"] >= 300
        and r["Sharpe"] >= 1.10
        and r["MaxDDPct"] <= 28.0
    )


def main():
    t0 = time.time()
    master_ts, sym_data = prepare_data()
    print(f"Loaded {len(SYMBOLS_18)} symbols, master_ts={len(master_ts)} bars in {time.time()-t0:.1f}s", flush=True)
    print(f"IS  window: 2021-12-20 -> 2024-07-01 UTC", flush=True)
    print(f"OOS window: 2024-07-01 -> 2026-12-01 UTC (gated behind IS pass: PF>=1.20, N>=300, Sharpe>=1.10, MaxDD<=28%)", flush=True)
    print("=" * 124, flush=True)

    candidates = []

    # (A) Keltner 4H & 1H
    for kc_mult in [1.5, 2.0, 2.5]:
        for exit_mode, tr_m in [("opp_band", 0.0), ("atr_trail", 3.5), ("atr_trail", 4.5)]:
            for tv in [0.60, 0.75, 0.90]:
                label = f"A_KC_4h_m{kc_mult}_{exit_mode}{tr_m if tr_m else ''}_tv{tv}"
                fn = make_keltner_strategy(
                    sym_data, tf="4h", kc_mult=kc_mult, exit_mode=exit_mode,
                    trail_mult=tr_m, target_ann_vol=tv, n_slots=12.0, both_sides=True,
                )
                candidates.append((label, 4, 1.25, fn))

    for kc_mult in [2.0, 2.5]:
        for exit_mode, tr_m in [("opp_band", 0.0), ("atr_trail", 4.0)]:
            for tv in [0.60, 0.75, 0.90]:
                label = f"A_KC_1h_m{kc_mult}_{exit_mode}{tr_m if tr_m else ''}_tv{tv}"
                fn = make_keltner_strategy(
                    sym_data, tf="1h", kc_mult=kc_mult, exit_mode=exit_mode,
                    trail_mult=tr_m, target_ann_vol=tv, n_slots=12.0, both_sides=True,
                )
                candidates.append((label, 1, 1.25, fn))

    # (B) 12H/24H Range Breakout + Vol Surge + Chandelier
    for lb in [12, 24]:
        for vm in [1.5, 2.0]:
            for tm in [4.0, 5.5]:
                for tv in [0.60, 0.75, 0.90]:
                    for tf_filt in [True, False]:
                        label = f"B_Rng{lb}h_v{vm}_Ch{tm}_tv{tv}_tf{int(tf_filt)}"
                        fn = make_range_vol_strategy(
                            sym_data, lookback_h=lb, vol_mult=vm, trail_mult=tm,
                            target_ann_vol=tv, n_slots=12.0, both_sides=True, trend_filter=tf_filt,
                        )
                        candidates.append((label, 1, 1.25, fn))

    # (C) Dual-Momentum 4H
    for lb in [12, 24, 42, 84]:
        for mode in ["btc_rel", "ema_align", "both"]:
            for tv in [0.60, 0.75, 0.90]:
                for bs in [False, True]:
                    label = f"C_DM4h_lb{lb}_{mode}_tv{tv}_bs{int(bs)}"
                    fn = make_dual_mom_4h_strategy(
                        sym_data, lb_4h=lb, mode=mode, target_ann_vol=tv,
                        n_slots=12.0, both_sides=bs,
                    )
                    candidates.append((label, 4, 1.25, fn))

    print(f"Testing {len(candidates)} configurations on IN-SAMPLE ONLY...", flush=True)
    passers = []

    for label, ev, max_lev, fn in candidates:
        r_comp = run_sim(master_ts, sym_data, SYMBOLS_18, fn, IS_START_TS, SPLIT_TS, eval_every_hours=ev, compound=True, max_gross_leverage=max_lev)
        r_fix = run_sim(master_ts, sym_data, SYMBOLS_18, fn, IS_START_TS, SPLIT_TS, eval_every_hours=ev, compound=False, max_gross_leverage=max_lev)
        pass_c = passes_is_gate(r_comp)
        pass_f = passes_is_gate(r_fix)
        if pass_c or pass_f or r_comp["Sharpe"] >= 0.95 or r_fix["Sharpe"] >= 0.95:
            tag = " [PASS]" if (pass_c or pass_f) else ""
            print(fmt_row(label + tag, "COMP", r_comp), flush=True)
            print(fmt_row(label + tag, "FIX", r_fix), flush=True)
        if pass_c or pass_f:
            passers.append((label, ev, max_lev, fn, r_comp, r_fix))

    print("=" * 124, flush=True)
    print(f"IS PASSERS COUNT: {len(passers)} (elapsed {time.time()-t0:.1f}s)", flush=True)

    if passers:
        passers.sort(key=lambda x: max(x[4]["Sharpe"], x[5]["Sharpe"]), reverse=True)
        print("\n>>> RUNNING ONE-SHOT OOS CHECK (2024-07-01 -> 2026-12-01) ON IS PASSERS <<<", flush=True)
        print("-" * 124, flush=True)
        for label, ev, max_lev, fn, _, _ in passers:
            o_comp = run_sim(master_ts, sym_data, SYMBOLS_18, fn, SPLIT_TS, OOS_END_TS, eval_every_hours=ev, compound=True, max_gross_leverage=max_lev)
            o_fix = run_sim(master_ts, sym_data, SYMBOLS_18, fn, SPLIT_TS, OOS_END_TS, eval_every_hours=ev, compound=False, max_gross_leverage=max_lev)
            print(fmt_row(label + " [OOS]", "COMP", o_comp), flush=True)
            print(fmt_row(label + " [OOS]", "FIX", o_fix), flush=True)

    print(f"\nTotal runtime: {time.time()-t0:.1f}s", flush=True)


if __name__ == "__main__":
    main()
