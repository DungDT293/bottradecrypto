"""
Binance Futures Order Flow Imbalance (OFI) Backtest (5-Year 18-Symbol Dataset)
Uses real taker_buy_base_vol (k[9]) and total_vol (k[5]) from cache_5y_18syms.pkl.

Strict Rules Enforced:
1. Reuses backtest_5y.load_or_download()
2. Zero lookahead: signals at bar t use ONLY closed candles (close_time <= ts_open[t], i.e. index <= t-1).
   Market orders execute at open[t] with 0.05% slippage + 0.05% taker fee on entry and SL/TS/Market exits.
   Limit TPs execute at exact TP price (0% slippage) + 0.02% maker fee.
   Fixed $5,000 starting capital, max 3 slots.
3. Strict IS/OOS split:
   - In-Sample (IS): ts < 2024-07-01 00:00:00 UTC
   - Out-of-Sample (OOS): ts >= 2024-07-01 00:00:00 UTC (2024-07-01 -> 2026-12)
   - Only if a candidate achieves PF >= 1.15, N >= 250, Net > 0, MaxDD < $1,750 on IS,
     run ONE OOS check on 2024-07-01 -> 2026-12.
"""

import datetime
import sys
import time
from pathlib import Path
import numpy as np

SCRATCH_ORIG = Path(r"C:\Users\Admin\.gemini\antigravity\brain\892fef53-13ba-4f16-b79f-a9e279f40774\scratch")
sys.path.insert(0, str(SCRATCH_ORIG))

import backtest_5y

# Constants
START_CAPITAL = 5000.0
MAX_SLOTS = 3
SLIPPAGE = 0.0005      # 0.05%
TAKER_FEE = 0.0005     # 0.05%
MAKER_FEE = 0.0002     # 0.02%
RISK_USD = 100.0       # 2% of $5,000 starting capital per trade
MAX_NOTIONAL_SLOT = 10000.0  # Max $10k notional per slot (2x equity)

IS_END_TS = int(datetime.datetime(2024, 7, 1, 0, 0, 0, tzinfo=datetime.timezone.utc).timestamp() * 1000)


def rolling_mean_std(arr: np.ndarray, window: int):
    """Causal rolling mean and std over `window` bars (including current index)."""
    n = len(arr)
    mean = np.full(n, np.nan, dtype=np.float64)
    std = np.full(n, np.nan, dtype=np.float64)
    valid = ~np.isnan(arr)
    valid_idx = np.where(valid)[0]
    if len(valid_idx) < window:
        return mean, std
    s0 = valid_idx[0]
    sub = arr[s0:]
    if np.isnan(sub).any():
        for i in range(s0 + window - 1, n):
            w = arr[i - window + 1: i + 1]
            if not np.isnan(w).any():
                mean[i] = np.mean(w)
                std[i] = np.std(w)
        return mean, std

    cs = np.concatenate(([0.0], np.cumsum(sub)))
    cs2 = np.concatenate(([0.0], np.cumsum(sub * sub)))
    m = (cs[window:] - cs[:-window]) / window
    v = (cs2[window:] - cs2[:-window]) / window - m * m
    v = np.maximum(v, 0.0)
    mean[s0 + window - 1:] = m
    std[s0 + window - 1:] = np.sqrt(v)
    return mean, std


def rolling_sum(arr: np.ndarray, window: int):
    n = len(arr)
    out = np.full(n, np.nan, dtype=np.float64)
    valid_idx = np.where(~np.isnan(arr))[0]
    if len(valid_idx) < window:
        return out
    s0 = valid_idx[0]
    sub = arr[s0:]
    if np.isnan(sub).any():
        for i in range(s0 + window - 1, n):
            w = arr[i - window + 1: i + 1]
            if not np.isnan(w).any():
                out[i] = np.sum(w)
        return out
    cs = np.concatenate(([0.0], np.cumsum(sub)))
    out[s0 + window - 1:] = cs[window:] - cs[:-window]
    return out


def ema_calc(arr: np.ndarray, span: int):
    n = len(arr)
    out = np.full(n, np.nan, dtype=np.float64)
    valid_idx = np.where(~np.isnan(arr))[0]
    if len(valid_idx) < span:
        return out
    s0 = valid_idx[0]
    alpha = 2.0 / (span + 1.0)
    val = np.mean(arr[s0: s0 + span])
    out[s0 + span - 1] = val
    for i in range(s0 + span, n):
        if np.isnan(arr[i]):
            out[i] = np.nan
        else:
            val = alpha * arr[i] + (1.0 - alpha) * val
            out[i] = val
    return out


def prepare_market_arrays(data_1h, idx_1h, symbols):
    """Align all 18 symbols onto BTCUSDT 1H open_time grid and precompute OFI & TA features."""
    ts_grid = np.array(idx_1h["BTCUSDT"][0], dtype=np.int64)
    T = len(ts_grid)
    S = len(symbols)

    opens = np.full((S, T), np.nan, dtype=np.float64)
    highs = np.full((S, T), np.nan, dtype=np.float64)
    lows = np.full((S, T), np.nan, dtype=np.float64)
    closes = np.full((S, T), np.nan, dtype=np.float64)
    vols = np.full((S, T), np.nan, dtype=np.float64)
    tbuys = np.full((S, T), np.nan, dtype=np.float64)

    for si, sym in enumerate(symbols):
        d = data_1h[sym]
        for ti, ts in enumerate(ts_grid):
            k = d.get(int(ts))
            if k is not None:
                opens[si, ti] = float(k[1])
                highs[si, ti] = float(k[2])
                lows[si, ti] = float(k[3])
                closes[si, ti] = float(k[4])
                vols[si, ti] = float(k[5])
                tbuys[si, ti] = float(k[9])

    atr14 = np.full((S, T), np.nan, dtype=np.float64)
    ema20 = np.full((S, T), np.nan, dtype=np.float64)
    ema50 = np.full((S, T), np.nan, dtype=np.float64)

    ofi_ratio_4 = np.full((S, T), np.nan, dtype=np.float64)
    ofi_ratio_12 = np.full((S, T), np.nan, dtype=np.float64)
    ofi_ratio_24 = np.full((S, T), np.nan, dtype=np.float64)

    ofi_z_4_168 = np.full((S, T), np.nan, dtype=np.float64)
    ofi_z_24_168 = np.full((S, T), np.nan, dtype=np.float64)
    ofi_z_24_336 = np.full((S, T), np.nan, dtype=np.float64)
    delta_z_4_168 = np.full((S, T), np.nan, dtype=np.float64)
    delta_z_24_168 = np.full((S, T), np.nan, dtype=np.float64)

    donch_hi_24 = np.full((S, T), np.nan, dtype=np.float64)
    donch_lo_24 = np.full((S, T), np.nan, dtype=np.float64)
    donch_hi_48 = np.full((S, T), np.nan, dtype=np.float64)
    donch_lo_48 = np.full((S, T), np.nan, dtype=np.float64)

    for si in range(S):
        hi = highs[si]
        lo = lows[si]
        cl = closes[si]
        v = vols[si]
        tb = tbuys[si]
        delta = 2.0 * tb - v

        tr = np.full(T, np.nan, dtype=np.float64)
        valid_idx = np.where(~np.isnan(cl))[0]
        if len(valid_idx) > 15:
            s0 = valid_idx[0]
            tr[s0] = hi[s0] - lo[s0]
            for i in range(s0 + 1, T):
                if np.isnan(cl[i]) or np.isnan(cl[i - 1]):
                    continue
                tr[i] = max(hi[i] - lo[i], abs(hi[i] - cl[i - 1]), abs(lo[i] - cl[i - 1]))
            atr = np.full(T, np.nan, dtype=np.float64)
            atr[s0 + 13] = np.nanmean(tr[s0: s0 + 14])
            for i in range(s0 + 14, T):
                if not np.isnan(tr[i]) and not np.isnan(atr[i - 1]):
                    atr[i] = (atr[i - 1] * 13.0 + tr[i]) / 14.0
            atr14[si] = atr

        ema20[si] = ema_calc(cl, 20)
        ema50[si] = ema_calc(cl, 50)

        for w, out_arr in [(4, ofi_ratio_4), (12, ofi_ratio_12), (24, ofi_ratio_24)]:
            sd = rolling_sum(delta, w)
            sv = rolling_sum(v, w)
            with np.errstate(divide="ignore", invalid="ignore"):
                r = np.where(sv > 0, sd / sv, np.nan)
            out_arr[si] = r

        m4, s4 = rolling_mean_std(ofi_ratio_4[si], 168)
        with np.errstate(divide="ignore", invalid="ignore"):
            ofi_z_4_168[si] = np.where(s4 > 1e-9, (ofi_ratio_4[si] - m4) / s4, np.nan)

        m24, s24 = rolling_mean_std(ofi_ratio_24[si], 168)
        with np.errstate(divide="ignore", invalid="ignore"):
            ofi_z_24_168[si] = np.where(s24 > 1e-9, (ofi_ratio_24[si] - m24) / s24, np.nan)

        m24_l, s24_l = rolling_mean_std(ofi_ratio_24[si], 336)
        with np.errstate(divide="ignore", invalid="ignore"):
            ofi_z_24_336[si] = np.where(s24_l > 1e-9, (ofi_ratio_24[si] - m24_l) / s24_l, np.nan)

        d4 = rolling_sum(delta, 4)
        md4, sd4 = rolling_mean_std(d4, 168)
        with np.errstate(divide="ignore", invalid="ignore"):
            delta_z_4_168[si] = np.where(sd4 > 1e-9, (d4 - md4) / sd4, np.nan)

        d24 = rolling_sum(delta, 24)
        md24, sd24 = rolling_mean_std(d24, 168)
        with np.errstate(divide="ignore", invalid="ignore"):
            delta_z_24_168[si] = np.where(sd24 > 1e-9, (d24 - md24) / sd24, np.nan)

        if len(valid_idx) > 50:
            s0 = valid_idx[0]
            for i in range(s0 + 24, T):
                donch_hi_24[si, i] = np.max(hi[i - 23: i + 1])
                donch_lo_24[si, i] = np.min(lo[i - 23: i + 1])
            for i in range(s0 + 48, T):
                donch_hi_48[si, i] = np.max(hi[i - 47: i + 1])
                donch_lo_48[si, i] = np.min(lo[i - 47: i + 1])

    return {
        "ts_grid": ts_grid,
        "symbols": symbols,
        "opens": opens,
        "highs": highs,
        "lows": lows,
        "closes": closes,
        "vols": vols,
        "tbuys": tbuys,
        "atr14": atr14,
        "ema20": ema20,
        "ema50": ema50,
        "ofi_ratio_4": ofi_ratio_4,
        "ofi_ratio_12": ofi_ratio_12,
        "ofi_ratio_24": ofi_ratio_24,
        "ofi_z_4_168": ofi_z_4_168,
        "ofi_z_24_168": ofi_z_24_168,
        "ofi_z_24_336": ofi_z_24_336,
        "delta_z_4_168": delta_z_4_168,
        "delta_z_24_168": delta_z_24_168,
        "donch_hi_24": donch_hi_24,
        "donch_lo_24": donch_lo_24,
        "donch_hi_48": donch_hi_48,
        "donch_lo_48": donch_lo_48,
    }


def simulate_trades(
    mkt,
    t_start: int,
    t_end: int,
    signal_fn,
    exit_mode: str = "tp_sl",
    sl_atr_mult: float = 2.0,
    tp_r_mult: float = 2.5,
    trail_atr_mult: float = 2.0,
    trail_act_r: float = 0.0,
    time_stop_h: int = 48,
    rebal_h: int = None,
    fixed_notional: float = None,
):
    """
    Zero-lookahead 1H bar-by-bar simulator.
    """
    opens = mkt["opens"]
    highs = mkt["highs"]
    lows = mkt["lows"]
    closes = mkt["closes"]
    atr14 = mkt["atr14"]
    ts_grid = mkt["ts_grid"]

    equity = START_CAPITAL
    peak_eq = equity
    max_dd_usd = 0.0
    open_pos = []
    closed = []

    for t in range(t_start, t_end):
        if rebal_h is not None and (t % rebal_h == 0) and open_pos:
            for pos in open_pos:
                si = pos["si"]
                op = opens[si, t]
                if np.isnan(op):
                    op = pos["last_cl"]
                exit_px = op * (1.0 - SLIPPAGE) if pos["side"] == 1 else op * (1.0 + SLIPPAGE)
                pnl_pct = (exit_px - pos["entry_px"]) / pos["entry_px"] if pos["side"] == 1 else (pos["entry_px"] - exit_px) / pos["entry_px"]
                gross = pos["notional"] * pos["rem_w"] * pnl_pct
                fee = pos["notional"] * pos["rem_w"] * TAKER_FEE
                pos["realized"] += (gross - fee)
                equity += (gross - fee)
                pos["exit_reason"] = "REBAL"
                pos["close_ts"] = int(ts_grid[t])
                closed.append(pos)
            open_pos = []

        if len(open_pos) < MAX_SLOTS and (rebal_h is None or t % rebal_h == 0):
            open_sis = {p["si"] for p in open_pos}
            cands = signal_fn(mkt, t, open_sis)
            for si, side, _score in cands:
                if len(open_pos) >= MAX_SLOTS:
                    break
                if si in open_sis:
                    continue
                op = opens[si, t]
                atr_prev = atr14[si, t - 1]
                if np.isnan(op) or np.isnan(atr_prev) or atr_prev <= 0 or op <= 0:
                    continue

                entry_px = op * (1.0 + SLIPPAGE) if side == 1 else op * (1.0 - SLIPPAGE)
                sl_dist = sl_atr_mult * atr_prev
                sl_px = entry_px - sl_dist if side == 1 else entry_px + sl_dist

                if fixed_notional is not None:
                    notional = fixed_notional
                else:
                    notional = min(RISK_USD / (sl_dist / entry_px), MAX_NOTIONAL_SLOT)

                entry_fee = notional * TAKER_FEE
                equity -= entry_fee

                tp1_px = entry_px + tp_r_mult * sl_dist if side == 1 else entry_px - tp_r_mult * sl_dist
                tp_half_px = entry_px + 2.0 * sl_dist if side == 1 else entry_px - 2.0 * sl_dist

                open_pos.append({
                    "si": si,
                    "side": side,
                    "entry_px": entry_px,
                    "sl_px": sl_px,
                    "init_sl_dist": sl_dist,
                    "tp_px": tp1_px,
                    "tp_half_px": tp_half_px,
                    "tp_half_hit": False,
                    "notional": notional,
                    "rem_w": 1.0,
                    "peak_px": entry_px,
                    "trail_active": (trail_act_r <= 0.0),
                    "age_h": 0,
                    "realized": -entry_fee,
                    "last_cl": op,
                    "exit_reason": None,
                    "close_ts": int(ts_grid[t]),
                })
                open_sis.add(si)

        still_open = []
        for pos in open_pos:
            si = pos["si"]
            op = opens[si, t]
            hi = highs[si, t]
            lo = lows[si, t]
            cl = closes[si, t]
            if np.isnan(hi) or np.isnan(lo) or np.isnan(cl):
                still_open.append(pos)
                continue

            pos["age_h"] += 1
            pos["last_cl"] = cl
            side = pos["side"]
            sl_px = pos["sl_px"]

            sl_hit = (lo <= sl_px) if side == 1 else (hi >= sl_px)
            if sl_hit:
                raw_px = min(op, sl_px) if side == 1 else max(op, sl_px)
                exit_px = raw_px * (1.0 - SLIPPAGE) if side == 1 else raw_px * (1.0 + SLIPPAGE)
                pnl_pct = (exit_px - pos["entry_px"]) / pos["entry_px"] if side == 1 else (pos["entry_px"] - exit_px) / pos["entry_px"]
                gross = pos["notional"] * pos["rem_w"] * pnl_pct
                fee = pos["notional"] * pos["rem_w"] * TAKER_FEE
                pos["realized"] += (gross - fee)
                equity += (gross - fee)
                pos["exit_reason"] = "SL_TS"
                pos["close_ts"] = int(ts_grid[t])
                closed.append(pos)
                continue

            if exit_mode == "tp_sl":
                tp_hit = (hi >= pos["tp_px"]) if side == 1 else (lo <= pos["tp_px"])
                if tp_hit:
                    exit_px = pos["tp_px"]
                    pnl_pct = (exit_px - pos["entry_px"]) / pos["entry_px"] if side == 1 else (pos["entry_px"] - exit_px) / pos["entry_px"]
                    gross = pos["notional"] * pos["rem_w"] * pnl_pct
                    fee = pos["notional"] * pos["rem_w"] * MAKER_FEE
                    pos["realized"] += (gross - fee)
                    equity += (gross - fee)
                    pos["exit_reason"] = "TP"
                    pos["close_ts"] = int(ts_grid[t])
                    closed.append(pos)
                    continue
            elif exit_mode == "half_tp_trail" and not pos["tp_half_hit"]:
                tp_hit = (hi >= pos["tp_half_px"]) if side == 1 else (lo <= pos["tp_half_px"])
                if tp_hit:
                    w = 0.5
                    exit_px = pos["tp_half_px"]
                    pnl_pct = (exit_px - pos["entry_px"]) / pos["entry_px"] if side == 1 else (pos["entry_px"] - exit_px) / pos["entry_px"]
                    gross = pos["notional"] * w * pnl_pct
                    fee = pos["notional"] * w * MAKER_FEE
                    pos["realized"] += (gross - fee)
                    equity += (gross - fee)
                    pos["rem_w"] -= w
                    pos["tp_half_hit"] = True
                    be_px = pos["entry_px"] * (1.001 if side == 1 else 0.999)
                    if side == 1 and be_px > pos["sl_px"]:
                        pos["sl_px"] = be_px
                    elif side == -1 and be_px < pos["sl_px"]:
                        pos["sl_px"] = be_px

            if exit_mode in ("atr_trail", "half_tp_trail"):
                atr_cur = atr14[si, t]
                if not np.isnan(atr_cur) and atr_cur > 0:
                    if side == 1:
                        if hi > pos["peak_px"]:
                            pos["peak_px"] = hi
                        fav_r = (pos["peak_px"] - pos["entry_px"]) / pos["init_sl_dist"]
                        if fav_r >= trail_act_r:
                            pos["trail_active"] = True
                        if pos["trail_active"]:
                            new_sl = pos["peak_px"] - trail_atr_mult * atr_cur
                            if new_sl > pos["sl_px"]:
                                pos["sl_px"] = new_sl
                    else:
                        if lo < pos["peak_px"]:
                            pos["peak_px"] = lo
                        fav_r = (pos["entry_px"] - pos["peak_px"]) / pos["init_sl_dist"]
                        if fav_r >= trail_act_r:
                            pos["trail_active"] = True
                        if pos["trail_active"]:
                            new_sl = pos["peak_px"] + trail_atr_mult * atr_cur
                            if new_sl < pos["sl_px"]:
                                pos["sl_px"] = new_sl

            if time_stop_h is not None and pos["age_h"] >= time_stop_h:
                exit_px = cl * (1.0 - SLIPPAGE) if side == 1 else cl * (1.0 + SLIPPAGE)
                pnl_pct = (exit_px - pos["entry_px"]) / pos["entry_px"] if side == 1 else (pos["entry_px"] - exit_px) / pos["entry_px"]
                gross = pos["notional"] * pos["rem_w"] * pnl_pct
                fee = pos["notional"] * pos["rem_w"] * TAKER_FEE
                pos["realized"] += (gross - fee)
                equity += (gross - fee)
                pos["exit_reason"] = "TIME"
                pos["close_ts"] = int(ts_grid[t])
                closed.append(pos)
                continue

            still_open.append(pos)

        open_pos = still_open

        if equity > peak_eq:
            peak_eq = equity
        dd_usd = peak_eq - equity
        if dd_usd > max_dd_usd:
            max_dd_usd = dd_usd

    if open_pos:
        t_last = t_end - 1
        for pos in open_pos:
            si = pos["si"]
            cl = closes[si, t_last]
            if np.isnan(cl):
                cl = pos["last_cl"]
            exit_px = cl * (1.0 - SLIPPAGE) if pos["side"] == 1 else cl * (1.0 + SLIPPAGE)
            pnl_pct = (exit_px - pos["entry_px"]) / pos["entry_px"] if pos["side"] == 1 else (pos["entry_px"] - exit_px) / pos["entry_px"]
            gross = pos["notional"] * pos["rem_w"] * pnl_pct
            fee = pos["notional"] * pos["rem_w"] * TAKER_FEE
            pos["realized"] += (gross - fee)
            equity += (gross - fee)
            pos["exit_reason"] = "EOD"
            pos["close_ts"] = int(ts_grid[t_last])
            closed.append(pos)

    return compute_metrics(closed, equity, max_dd_usd)


def compute_metrics(closed, final_equity, max_dd_usd):
    n = len(closed)
    if n == 0:
        return {"N": 0, "WR": 0.0, "PF": 0.0, "Net": 0.0, "MaxDD": 0.0, "yearly": {}}
    wins = [c["realized"] for c in closed if c["realized"] > 0]
    losses = [c["realized"] for c in closed if c["realized"] < 0]
    gross_win = sum(wins)
    gross_loss = abs(sum(losses))
    pf = gross_win / gross_loss if gross_loss > 0 else 99.9
    wr = len(wins) / n * 100.0
    net = final_equity - START_CAPITAL
    yearly = {}
    for c in closed:
        yr = datetime.datetime.fromtimestamp(c["close_ts"] / 1000, datetime.timezone.utc).strftime("%Y")
        yearly[yr] = yearly.get(yr, 0.0) + c["realized"]
    return {"N": n, "WR": wr, "PF": pf, "Net": net, "MaxDD": max_dd_usd, "yearly": yearly}


def print_row(label, m):
    yr_str = " ".join(f"{y}:{v:+.0f}$" for y, v in sorted(m["yearly"].items()))
    qual = "PASS" if (m["PF"] >= 1.15 and m["N"] >= 250 and m["Net"] > 0 and m["MaxDD"] < 1750.0) else "    "
    print(
        f"[{qual}] {label:<44} | N={m['N']:>4} | WR={m['WR']:>5.1f}% | PF={m['PF']:>4.2f} | "
        f"Net=${m['Net']:>+8.1f} ({m['Net']/START_CAPITAL*100:>+6.1f}%) | MaxDD=${m['MaxDD']:>6.1f} | {yr_str}",
        flush=True,
    )


def make_sig_family_a(feat_key: str, z_thresh: float, scan_every_h: int = 1, allow_short: bool = True):
    def sig(mkt, t, open_sis):
        if t % scan_every_h != 0:
            return []
        arr = mkt[feat_key][:, t - 1]
        out = []
        for si in range(len(mkt["symbols"])):
            if si in open_sis:
                continue
            v = arr[si]
            if np.isnan(v):
                continue
            if v >= z_thresh:
                out.append((si, 1, abs(v)))
            elif allow_short and v <= -z_thresh:
                out.append((si, -1, abs(v)))
        out.sort(key=lambda x: x[2], reverse=True)
        return out
    return sig


def make_sig_family_b_rebal(feat_key: str, top_k: int = 1, bot_k: int = 1, min_abs_z: float = 0.0):
    def sig(mkt, t, open_sis):
        arr = mkt[feat_key][:, t - 1]
        valid = [(si, arr[si]) for si in range(len(mkt["symbols"])) if not np.isnan(arr[si])]
        if len(valid) < 8:
            return []
        valid.sort(key=lambda x: x[1], reverse=True)
        out = []
        for si, val in valid[:top_k]:
            if val >= min_abs_z:
                out.append((si, 1, val))
        for si, val in valid[-bot_k:]:
            if val <= -min_abs_z:
                out.append((si, -1, abs(val)))
        return out
    return sig


def make_sig_family_c(
    ofi_key: str,
    z_thresh: float,
    price_mode: str = "donch24",
    scan_every_h: int = 1,
):
    def sig(mkt, t, open_sis):
        if t % scan_every_h != 0 or t < 50:
            return []
        ofi = mkt[ofi_key][:, t - 1]
        cl = mkt["closes"][:, t - 1]
        e20 = mkt["ema20"][:, t - 1]
        e50 = mkt["ema50"][:, t - 1]
        dhi24 = mkt["donch_hi_24"][:, t - 2]
        dlo24 = mkt["donch_lo_24"][:, t - 2]
        dhi48 = mkt["donch_hi_48"][:, t - 2]
        dlo48 = mkt["donch_lo_48"][:, t - 2]

        out = []
        for si in range(len(mkt["symbols"])):
            if si in open_sis:
                continue
            v = ofi[si]
            c = cl[si]
            if np.isnan(v) or np.isnan(c):
                continue

            long_ok, short_ok = False, False
            if price_mode == "donch24":
                if not np.isnan(dhi24[si]) and c > dhi24[si]:
                    long_ok = True
                if not np.isnan(dlo24[si]) and c < dlo24[si]:
                    short_ok = True
            elif price_mode == "donch48":
                if not np.isnan(dhi48[si]) and c > dhi48[si]:
                    long_ok = True
                if not np.isnan(dlo48[si]) and c < dlo48[si]:
                    short_ok = True
            elif price_mode == "ema_trend":
                if not np.isnan(e20[si]) and not np.isnan(e50[si]):
                    if c > e20[si] > e50[si]:
                        long_ok = True
                    elif c < e20[si] < e50[si]:
                        short_ok = True
            elif price_mode == "donch24_ema":
                if not np.isnan(dhi24[si]) and not np.isnan(e50[si]) and c > dhi24[si] and c > e50[si]:
                    long_ok = True
                if not np.isnan(dlo24[si]) and not np.isnan(e50[si]) and c < dlo24[si] and c < e50[si]:
                    short_ok = True

            if long_ok and v >= z_thresh:
                out.append((si, 1, v))
            elif short_ok and v <= -z_thresh:
                out.append((si, -1, abs(v)))

        out.sort(key=lambda x: x[2], reverse=True)
        return out
    return sig


def main():
    t0 = time.time()
    data_1h, idx_1h, _idx_4h, _idx_2h, _idx_1d = backtest_5y.load_or_download()
    mkt = prepare_market_arrays(data_1h, idx_1h, backtest_5y.SYMBOLS)
    ts_grid = mkt["ts_grid"]

    is_mask = ts_grid < IS_END_TS
    is_end_idx = int(np.sum(is_mask))
    is_start_idx = 400
    oos_start_idx = is_end_idx
    oos_end_idx = len(ts_grid)

    dt_start = datetime.datetime.fromtimestamp(ts_grid[is_start_idx] / 1000, datetime.timezone.utc).strftime("%Y-%m-%d")
    dt_split = datetime.datetime.fromtimestamp(ts_grid[is_end_idx] / 1000, datetime.timezone.utc).strftime("%Y-%m-%d")
    dt_end = datetime.datetime.fromtimestamp(ts_grid[-1] / 1000, datetime.timezone.utc).strftime("%Y-%m-%d")
    print(f"\nData aligned ({time.time()-t0:.1f}s): IS=[{dt_start} -> {dt_split}) ({is_end_idx-is_start_idx} bars), "
          f"OOS=[{dt_split} -> {dt_end}] ({oos_end_idx-oos_start_idx} bars)", flush=True)
    print(f"Rules: $5,000 start, max 3 slots, 0.05% slip + 0.05% taker (0.02% maker on Limit TP), "
          f"IS Pass Gate: PF>=1.15, N>=250, Net>0, MaxDD<$1,750\n", flush=True)

    candidates = []

    print("=== FAMILY A: Cumulative 4H/24H Taker Imbalance Z-Score Momentum (IN-SAMPLE) ===", flush=True)
    fam_a_configs = [
        ("A1: 4H OFI_Z>=2.0 | SL2.0 TP2.5 TS48h", make_sig_family_a("ofi_z_4_168", 2.0, 1), dict(exit_mode="tp_sl", sl_atr_mult=2.0, tp_r_mult=2.5, time_stop_h=48)),
        ("A2: 4H OFI_Z>=2.5 | SL2.0 TP2.5 TS48h", make_sig_family_a("ofi_z_4_168", 2.5, 1), dict(exit_mode="tp_sl", sl_atr_mult=2.0, tp_r_mult=2.5, time_stop_h=48)),
        ("A3: 4H OFI_Z>=2.0 (4H scan) | SL2.0 TP3.0", make_sig_family_a("ofi_z_4_168", 2.0, 4), dict(exit_mode="tp_sl", sl_atr_mult=2.0, tp_r_mult=3.0, time_stop_h=72)),
        ("A4: 24H OFI_Z>=1.5 | SL2.0 TP2.5 TS48h", make_sig_family_a("ofi_z_24_168", 1.5, 4), dict(exit_mode="tp_sl", sl_atr_mult=2.0, tp_r_mult=2.5, time_stop_h=48)),
        ("A5: 24H OFI_Z>=2.0 | SL2.0 TP2.5 TS48h", make_sig_family_a("ofi_z_24_168", 2.0, 4), dict(exit_mode="tp_sl", sl_atr_mult=2.0, tp_r_mult=2.5, time_stop_h=48)),
        ("A6: 24H OFI_Z>=2.0 (336h) | SL2.0 TP3.0", make_sig_family_a("ofi_z_24_336", 2.0, 4), dict(exit_mode="tp_sl", sl_atr_mult=2.0, tp_r_mult=3.0, time_stop_h=72)),
        ("A7: 4H Delta_Z>=2.0 | SL2.0 TP2.5 TS48h", make_sig_family_a("delta_z_4_168", 2.0, 1), dict(exit_mode="tp_sl", sl_atr_mult=2.0, tp_r_mult=2.5, time_stop_h=48)),
        ("A8: 24H Delta_Z>=2.0 | SL2.0 TP2.5 TS48h", make_sig_family_a("delta_z_24_168", 2.0, 4), dict(exit_mode="tp_sl", sl_atr_mult=2.0, tp_r_mult=2.5, time_stop_h=48)),
    ]
    for label, sig_fn, kw in fam_a_configs:
        m = simulate_trades(mkt, is_start_idx, is_end_idx, sig_fn, **kw)
        print_row(label, m)
        candidates.append((label, sig_fn, kw, m))

    print("\n=== FAMILY B: Cross-Sectional OFI Ranking (IN-SAMPLE) ===", flush=True)
    fam_b_configs = [
        ("B1: XS 4H OFI_Ratio Top1/Bot1 Rebal 4H", make_sig_family_b_rebal("ofi_ratio_4", 1, 1, 0.0), dict(exit_mode="tp_sl", sl_atr_mult=3.0, tp_r_mult=5.0, rebal_h=4, fixed_notional=2500.0)),
        ("B2: XS 12H OFI_Ratio Top1/Bot1 Rebal 12H", make_sig_family_b_rebal("ofi_ratio_12", 1, 1, 0.0), dict(exit_mode="tp_sl", sl_atr_mult=3.0, tp_r_mult=5.0, rebal_h=12, fixed_notional=2500.0)),
        ("B3: XS 24H OFI_Ratio Top1/Bot1 Rebal 24H", make_sig_family_b_rebal("ofi_ratio_24", 1, 1, 0.0), dict(exit_mode="tp_sl", sl_atr_mult=3.0, tp_r_mult=5.0, rebal_h=24, fixed_notional=2500.0)),
        ("B4: XS 24H OFI_Z Top1/Bot1 Rebal 24H", make_sig_family_b_rebal("ofi_z_24_168", 1, 1, 0.0), dict(exit_mode="tp_sl", sl_atr_mult=3.0, tp_r_mult=5.0, rebal_h=24, fixed_notional=2500.0)),
        ("B5: XS 4H OFI_Z Top1/Bot1 |Z|>=1.5 SL2 TP2.5", make_sig_family_b_rebal("ofi_z_4_168", 1, 1, 1.5), dict(exit_mode="tp_sl", sl_atr_mult=2.0, tp_r_mult=2.5, time_stop_h=24)),
        ("B6: XS 24H OFI_Z Top1/Bot1 |Z|>=1.5 SL2 TP2.5", make_sig_family_b_rebal("ofi_z_24_168", 1, 1, 1.5), dict(exit_mode="tp_sl", sl_atr_mult=2.0, tp_r_mult=2.5, time_stop_h=48)),
    ]
    for label, sig_fn, kw in fam_b_configs:
        m = simulate_trades(mkt, is_start_idx, is_end_idx, sig_fn, **kw)
        print_row(label, m)
        candidates.append((label, sig_fn, kw, m))

    print("\n=== FAMILY C: OFI + Price Trend/Breakout + ATR Trailing Stop (IN-SAMPLE) ===", flush=True)
    fam_c_configs = [
        ("C1: Donch24 + 4H OFI_Z>=1.0 | Trail2.0", make_sig_family_c("ofi_z_4_168", 1.0, "donch24", 1), dict(exit_mode="atr_trail", sl_atr_mult=2.0, trail_atr_mult=2.0, trail_act_r=0.0, time_stop_h=96)),
        ("C2: Donch24 + 4H OFI_Z>=1.5 | Trail2.5", make_sig_family_c("ofi_z_4_168", 1.5, "donch24", 1), dict(exit_mode="atr_trail", sl_atr_mult=2.0, trail_atr_mult=2.5, trail_act_r=0.5, time_stop_h=96)),
        ("C3: Donch48 + 4H OFI_Z>=1.0 | Trail2.5", make_sig_family_c("ofi_z_4_168", 1.0, "donch48", 1), dict(exit_mode="atr_trail", sl_atr_mult=2.0, trail_atr_mult=2.5, trail_act_r=0.5, time_stop_h=120)),
        ("C4: Donch48 + 24H OFI_Z>=1.0 | Trail2.5", make_sig_family_c("ofi_z_24_168", 1.0, "donch48", 1), dict(exit_mode="atr_trail", sl_atr_mult=2.0, trail_atr_mult=2.5, trail_act_r=0.5, time_stop_h=120)),
        ("C5: EMA20/50 + 4H OFI_Z>=1.5 | Trail2.0", make_sig_family_c("ofi_z_4_168", 1.5, "ema_trend", 4), dict(exit_mode="atr_trail", sl_atr_mult=2.0, trail_atr_mult=2.0, trail_act_r=0.5, time_stop_h=96)),
        ("C6: Donch24+EMA50 + 24H OFI_Z>=1.0 | HalfTP+Tr", make_sig_family_c("ofi_z_24_168", 1.0, "donch24_ema", 1), dict(exit_mode="half_tp_trail", sl_atr_mult=2.0, trail_atr_mult=2.0, trail_act_r=0.5, time_stop_h=120)),
        ("C7: Donch48 + 24H OFI_Z>=1.5 | Trail3.0", make_sig_family_c("ofi_z_24_168", 1.5, "donch48", 1), dict(exit_mode="atr_trail", sl_atr_mult=2.0, trail_atr_mult=3.0, trail_act_r=1.0, time_stop_h=120)),
        ("C8: Donch24 + 4H OFI_Z>=1.0 | HalfTP+Trail2.5", make_sig_family_c("ofi_z_4_168", 1.0, "donch24", 1), dict(exit_mode="half_tp_trail", sl_atr_mult=2.0, trail_atr_mult=2.5, trail_act_r=0.5, time_stop_h=120)),
    ]
    for label, sig_fn, kw in fam_c_configs:
        m = simulate_trades(mkt, is_start_idx, is_end_idx, sig_fn, **kw)
        print_row(label, m)
        candidates.append((label, sig_fn, kw, m))

    print("\n=== FAMILY D: OFI Exhaustion / Trend-Pullback / Absorption & Contrarian XS (IN-SAMPLE) ===", flush=True)
    def make_sig_contrarian(feat_key: str, z_thresh: float, scan_every_h: int = 4):
        def sig(mkt, t, open_sis):
            if t % scan_every_h != 0:
                return []
            arr = mkt[feat_key][:, t - 1]
            out = []
            for si in range(len(mkt["symbols"])):
                if si in open_sis:
                    continue
                v = arr[si]
                if np.isnan(v):
                    continue
                if v >= z_thresh:
                    out.append((si, -1, abs(v)))
                elif v <= -z_thresh:
                    out.append((si, 1, abs(v)))
            out.sort(key=lambda x: x[2], reverse=True)
            return out
        return sig

    def make_sig_trend_pullback(ofi_key: str, z_thresh: float, scan_every_h: int = 4):
        def sig(mkt, t, open_sis):
            if t % scan_every_h != 0 or t < 50:
                return []
            ofi = mkt[ofi_key][:, t - 1]
            cl = mkt["closes"][:, t - 1]
            e20 = mkt["ema20"][:, t - 1]
            e50 = mkt["ema50"][:, t - 1]
            out = []
            for si in range(len(mkt["symbols"])):
                if si in open_sis:
                    continue
                v, c, a20, a50 = ofi[si], cl[si], e20[si], e50[si]
                if np.isnan(v) or np.isnan(c) or np.isnan(a20) or np.isnan(a50):
                    continue
                if c > a20 > a50 and v <= -z_thresh:
                    out.append((si, 1, abs(v)))
                elif c < a20 < a50 and v >= z_thresh:
                    out.append((si, -1, abs(v)))
            out.sort(key=lambda x: x[2], reverse=True)
            return out
        return sig

    def make_sig_xs_contrarian(feat_key: str, top_k: int = 1, bot_k: int = 1):
        def sig(mkt, t, open_sis):
            arr = mkt[feat_key][:, t - 1]
            valid = [(si, arr[si]) for si in range(len(mkt["symbols"])) if not np.isnan(arr[si])]
            if len(valid) < 8:
                return []
            valid.sort(key=lambda x: x[1], reverse=True)
            out = []
            for si, val in valid[-bot_k:]:
                out.append((si, 1, abs(val)))
            for si, val in valid[:top_k]:
                out.append((si, -1, abs(val)))
            return out
        return sig

    fam_d_configs = [
        ("D1: Fade 4H OFI_Z>=2.5 | SL2.5 TP2.0 TS48h", make_sig_contrarian("ofi_z_4_168", 2.5, 4), dict(exit_mode="tp_sl", sl_atr_mult=2.5, tp_r_mult=2.0, time_stop_h=48)),
        ("D2: Fade 24H OFI_Z>=2.0 | SL2.5 TP2.0 TS48h", make_sig_contrarian("ofi_z_24_168", 2.0, 4), dict(exit_mode="tp_sl", sl_atr_mult=2.5, tp_r_mult=2.0, time_stop_h=48)),
        ("D3: XS Contrarian 24H OFI_Ratio Rebal 24H", make_sig_xs_contrarian("ofi_ratio_24", 1, 1), dict(exit_mode="tp_sl", sl_atr_mult=3.0, tp_r_mult=5.0, rebal_h=24, fixed_notional=2500.0)),
        ("D4: XS Contrarian 24H OFI_Ratio Rebal 48H", make_sig_xs_contrarian("ofi_ratio_24", 1, 1), dict(exit_mode="tp_sl", sl_atr_mult=3.0, tp_r_mult=5.0, rebal_h=48, fixed_notional=2500.0)),
        ("D5: EMA20/50 + 4H OFI_Z<=-1.5 Pullback | TP2.5", make_sig_trend_pullback("ofi_z_4_168", 1.5, 4), dict(exit_mode="tp_sl", sl_atr_mult=2.5, tp_r_mult=2.5, time_stop_h=72)),
        ("D6: EMA20/50 + 4H OFI_Z<=-2.0 Pullback | Trail2.5", make_sig_trend_pullback("ofi_z_4_168", 2.0, 4), dict(exit_mode="atr_trail", sl_atr_mult=2.5, trail_atr_mult=2.5, trail_act_r=0.5, time_stop_h=96)),
    ]
    for label, sig_fn, kw in fam_d_configs:
        m = simulate_trades(mkt, is_start_idx, is_end_idx, sig_fn, **kw)
        print_row(label, m)
        candidates.append((label, sig_fn, kw, m))

    passing = [
        (label, sig_fn, kw, m)
        for label, sig_fn, kw, m in candidates
        if m["PF"] >= 1.15 and m["N"] >= 250 and m["Net"] > 0 and m["MaxDD"] < 1750.0
    ]

    print("\n=== OUT-OF-SAMPLE CHECK (2024-07-01 -> 2026-12) ===", flush=True)
    if not passing:
        print("NO candidate passed the strict IS gate (PF >= 1.15, N >= 250, Net > 0, MaxDD < $1,750). OOS check skipped.", flush=True)
    else:
        passing.sort(key=lambda x: x[3]["PF"], reverse=True)
        best_label, best_sig, best_kw, best_is = passing[0]
        print(f"Best IS Qualifying Candidate ({len(passing)} total passed): {best_label}", flush=True)
        m_oos = simulate_trades(mkt, oos_start_idx, oos_end_idx, best_sig, **best_kw)
        print_row(f"OOS: {best_label}", m_oos)


if __name__ == "__main__":
    main()
