"""
Volatility-Managed Time-Series Momentum (TSMOM) & Keltner/EMA-Envelope Breakout Backtest
========================================================================================
Strict Rules:
- Reuses cache_5y_18syms.pkl via backtest_5y.load_or_download()
- Zero lookahead: only closed candles (close_time <= ts)
- Market execution at 1H bar `open` with 0.05% slippage + 0.05% taker fee on entry & exit
- Fixed $5,000 starting capital
- Strict IS/OOS split:
    IS : ts < 2024-07-01 00:00:00 UTC
    OOS: ts >= 2024-07-01 00:00:00 UTC (only run ONCE if IS passes PF>=1.15, N>=250, Net>0, MaxDD<$1,750)
"""

import bisect
import datetime
import math
import sys
from pathlib import Path

import numpy as np

SCRATCH_ORIG = Path(r"C:\Users\Admin\.gemini\antigravity\brain\892fef53-13ba-4f16-b79f-a9e279f40774\scratch")
sys.path.insert(0, str(SCRATCH_ORIG))

import backtest_5y  # noqa: E402

SYMBOLS_18 = backtest_5y.SYMBOLS
SYMBOLS_TOP5 = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT"]

START_CAPITAL = 5000.0
SLIPPAGE = 0.0005   # 0.05%
TAKER_FEE = 0.0005  # 0.05%

SPLIT_TS = int(datetime.datetime(2024, 7, 1, 0, 0, tzinfo=datetime.timezone.utc).timestamp() * 1000)
# Warmup start for IS: 2021-12-20 00:00:00 UTC (gives >30 days after 2021-11-17)
IS_START_TS = int(datetime.datetime(2021, 12, 20, 0, 0, tzinfo=datetime.timezone.utc).timestamp() * 1000)


def ema_series(arr: np.ndarray, span: int) -> np.ndarray:
    alpha = 2.0 / (span + 1.0)
    out = np.empty_like(arr, dtype=np.float64)
    out[0] = arr[0]
    for i in range(1, len(arr)):
        out[i] = alpha * arr[i] + (1.0 - alpha) * out[i - 1]
    return out


def atr_series(high: np.ndarray, low: np.ndarray, close: np.ndarray, span: int) -> np.ndarray:
    tr = np.empty_like(close, dtype=np.float64)
    tr[0] = high[0] - low[0]
    for i in range(1, len(close)):
        tr[i] = max(
            high[i] - low[i],
            abs(high[i] - close[i - 1]),
            abs(low[i] - close[i - 1]),
        )
    return ema_series(tr, span)


def realized_vol_series(close: np.ndarray, window: int, annualize_factor: float) -> np.ndarray:
    log_ret = np.zeros_like(close, dtype=np.float64)
    log_ret[1:] = np.log(np.maximum(close[1:], 1e-12) / np.maximum(close[:-1], 1e-12))
    vol = np.full_like(close, np.nan, dtype=np.float64)
    for i in range(window, len(close)):
        vol[i] = np.std(log_ret[i - window + 1:i + 1], ddof=1) * math.sqrt(annualize_factor)
    return vol


def prepare_data():
    data_1h, idx_1h, idx_4h, idx_2h, idx_1d = backtest_5y.load_or_download()
    master_ts = np.array(idx_1h["BTCUSDT"][0], dtype=np.int64)

    sym_data = {}
    for sym in SYMBOLS_18:
        # 1H dict for fast lookup by open_time
        k1 = idx_1h[sym][1]
        h1_map = {int(k[0]): (float(k[1]), float(k[2]), float(k[3]), float(k[4])) for k in k1}

        # 4H arrays keyed by close_time
        k4 = idx_4h[sym][1]
        t4_close = np.array([int(k[6]) for k in k4], dtype=np.int64)
        o4 = np.array([float(k[1]) for k in k4], dtype=np.float64)
        h4 = np.array([float(k[2]) for k in k4], dtype=np.float64)
        l4 = np.array([float(k[3]) for k in k4], dtype=np.float64)
        c4 = np.array([float(k[4]) for k in k4], dtype=np.float64)

        # 1D arrays keyed by close_time
        k1d = idx_1d[sym][1]
        t1d_close = np.array([int(k[6]) for k in k1d], dtype=np.int64)
        o1d = np.array([float(k[1]) for k in k1d], dtype=np.float64)
        h1d = np.array([float(k[2]) for k in k1d], dtype=np.float64)
        l1d = np.array([float(k[3]) for k in k1d], dtype=np.float64)
        c1d = np.array([float(k[4]) for k in k1d], dtype=np.float64)

        sym_data[sym] = {
            "h1_map": h1_map,
            "t4_close": t4_close, "o4": o4, "h4": h4, "l4": l4, "c4": c4,
            "t1d_close": t1d_close, "o1d": o1d, "h1d": h1d, "l1d": l1d, "c1d": c1d,
        }
    return master_ts, sym_data


def run_portfolio_sim(
    master_ts: np.ndarray,
    sym_data: dict,
    symbols: list,
    target_fn,
    ts_start: int,
    ts_end: int,
    eval_every_hours: int = 24,
    max_gross_leverage: float = 2.0,
    rebalance_threshold: float = 0.0,
):
    """
    Zero-lookahead 1H portfolio simulator.
    - At bar `ts` (open_time of 1H bar), if (bar_idx % eval_every_hours == 0), calls `target_fn(sym, ts, equity)`.
    - `target_fn` returns `(side, target_notional)` where side in {1, -1, 0}.
    - Orders execute at `open` of 1H bar `ts` with 0.05% slippage + 0.05% taker fee.
    - Mark-to-market equity tracked at every 1H bar close for true MaxDD.
    """
    mask = (master_ts >= ts_start) & (master_ts < ts_end)
    sim_ts = master_ts[mask]

    equity = START_CAPITAL
    peak_mtm = START_CAPITAL
    max_dd = 0.0
    max_dd_pct = 0.0

    # positions[sym] = {"side": 1|-1, "qty": float, "entry_px": float, "entry_fee": float, "open_ts": int}
    positions = {}
    closed_trades = []
    hourly_equity = []

    for idx_b, ts in enumerate(sim_ts):
        ts_int = int(ts)

        # Evaluate signals & execute at 1H open on scheduled eval bars
        if idx_b % eval_every_hours == 0:
            desired = {}
            total_req_notional = 0.0
            for sym in symbols:
                bar = sym_data[sym]["h1_map"].get(ts_int)
                if bar is None:
                    continue
                side, req_notional = target_fn(sym, ts_int, equity)
                if side != 0 and req_notional > 0:
                    desired[sym] = (side, req_notional)
                    total_req_notional += req_notional
                else:
                    desired[sym] = (0, 0.0)

            # Portfolio gross leverage cap (Barroso & Santa-Clara safety cap)
            cap_notional = equity * max_gross_leverage
            scale = 1.0
            if total_req_notional > cap_notional and total_req_notional > 0:
                scale = cap_notional / total_req_notional

            for sym, (des_side, req_not) in desired.items():
                des_not = req_not * scale
                bar = sym_data[sym]["h1_map"].get(ts_int)
                if bar is None:
                    continue
                open_px = bar[0]
                cur = positions.get(sym)

                if cur is not None:
                    cur_side = cur["side"]
                    cur_not = cur["qty"] * open_px
                    # Case 1: Exit or Flip
                    if des_side != cur_side:
                        exit_px = open_px * (1.0 - SLIPPAGE) if cur_side == 1 else open_px * (1.0 + SLIPPAGE)
                        gross_pnl = cur["qty"] * (exit_px - cur["entry_px"]) * cur_side
                        exit_fee = (cur["qty"] * exit_px) * TAKER_FEE
                        net_delta = gross_pnl - exit_fee
                        equity += net_delta
                        total_trade_pnl = net_delta - cur["entry_fee"]
                        closed_trades.append({
                            "symbol": sym,
                            "side": cur_side,
                            "pnl": total_trade_pnl,
                            "open_ts": cur["open_ts"],
                            "close_ts": ts_int,
                        })
                        del positions[sym]
                        cur = None
                    # Case 2: Same side, optional size rebalance if threshold > 0
                    elif rebalance_threshold > 0 and cur_not > 0:
                        rel_diff = abs(des_not - cur_not) / cur_not
                        if rel_diff >= rebalance_threshold:
                            # Close and reopen only if meaningfully different, or adjust delta
                            delta_not = des_not - cur_not
                            if delta_not > 0:
                                add_px = open_px * (1.0 + SLIPPAGE) if cur_side == 1 else open_px * (1.0 - SLIPPAGE)
                                add_qty = delta_not / add_px
                                add_fee = delta_not * TAKER_FEE
                                equity -= add_fee
                                new_qty = cur["qty"] + add_qty
                                cur["entry_px"] = (cur["qty"] * cur["entry_px"] + add_qty * add_px) / new_qty
                                cur["qty"] = new_qty
                                cur["entry_fee"] += add_fee
                            else:
                                trim_qty = min(cur["qty"], abs(delta_not) / open_px)
                                if trim_qty > 0:
                                    exit_px = open_px * (1.0 - SLIPPAGE) if cur_side == 1 else open_px * (1.0 + SLIPPAGE)
                                    gross_pnl = trim_qty * (exit_px - cur["entry_px"]) * cur_side
                                    exit_fee = (trim_qty * exit_px) * TAKER_FEE
                                    equity += (gross_pnl - exit_fee)
                                    cur["qty"] -= trim_qty

                # Open new position if flat and des_side != 0
                if cur is None and des_side != 0 and des_not >= 10.0 and equity > 50.0:
                    entry_px = open_px * (1.0 + SLIPPAGE) if des_side == 1 else open_px * (1.0 - SLIPPAGE)
                    qty = des_not / entry_px
                    entry_fee = des_not * TAKER_FEE
                    equity -= entry_fee
                    positions[sym] = {
                        "side": des_side,
                        "qty": qty,
                        "entry_px": entry_px,
                        "entry_fee": entry_fee,
                        "open_ts": ts_int,
                    }

        # Mark-to-market at 1H close
        unrealized = 0.0
        for sym, pos in positions.items():
            bar = sym_data[sym]["h1_map"].get(ts_int)
            if bar is not None:
                close_px = bar[3]
                unrealized += pos["qty"] * (close_px - pos["entry_px"]) * pos["side"]
        mtm = equity + unrealized
        if mtm > peak_mtm:
            peak_mtm = mtm
        dd = peak_mtm - mtm
        if dd > max_dd:
            max_dd = dd
            max_dd_pct = (dd / peak_mtm * 100.0) if peak_mtm > 0 else 0.0
        hourly_equity.append(mtm)

    # Close any remaining open positions at the final bar's close for final accounting
    final_ts = int(sim_ts[-1])
    for sym, pos in list(positions.items()):
        bar = sym_data[sym]["h1_map"].get(final_ts)
        if bar is not None:
            close_px = bar[3]
            exit_px = close_px * (1.0 - SLIPPAGE) if pos["side"] == 1 else close_px * (1.0 + SLIPPAGE)
            gross_pnl = pos["qty"] * (exit_px - pos["entry_px"]) * pos["side"]
            exit_fee = (pos["qty"] * exit_px) * TAKER_FEE
            net_delta = gross_pnl - exit_fee
            equity += net_delta
            closed_trades.append({
                "symbol": sym,
                "side": pos["side"],
                "pnl": net_delta - pos["entry_fee"],
                "open_ts": pos["open_ts"],
                "close_ts": final_ts,
            })

    n_trades = len(closed_trades)
    wins = [t["pnl"] for t in closed_trades if t["pnl"] > 0]
    losses = [t["pnl"] for t in closed_trades if t["pnl"] < 0]
    gross_win = sum(wins)
    gross_loss = abs(sum(losses))
    pf = (gross_win / gross_loss) if gross_loss > 0 else (99.9 if gross_win > 0 else 0.0)
    wr = (len(wins) / n_trades * 100.0) if n_trades > 0 else 0.0
    net_usd = equity - START_CAPITAL
    net_pct = net_usd / START_CAPITAL * 100.0

    # Daily Sharpe from hourly MTM
    eq_arr = np.array(hourly_equity, dtype=np.float64)
    daily_eq = eq_arr[::24]
    if len(daily_eq) > 2:
        d_ret = np.diff(daily_eq) / np.maximum(daily_eq[:-1], 1e-9)
        sharpe = (np.mean(d_ret) / np.std(d_ret, ddof=1) * math.sqrt(365.0)) if np.std(d_ret, ddof=1) > 0 else 0.0
    else:
        sharpe = 0.0

    return {
        "N": n_trades,
        "WR": wr,
        "PF": pf,
        "NetUSD": net_usd,
        "NetPct": net_pct,
        "MaxDD": max_dd,
        "MaxDDPct": max_dd_pct,
        "Sharpe": sharpe,
        "EndEq": equity,
    }


def make_tsmom_fn(
    sym_data: dict,
    symbols: list,
    lookbacks_days: list,
    vol_window_days: int = 20,
    target_ann_vol: float = 0.25,
    timeframe: str = "1D",
    long_only: bool = False,
    deadband_vol: float = 0.0,
    max_coin_weight: float = 1.5,
):
    """
    TSMOM with Barroso & Santa-Clara inverse-volatility scaling.
    If timeframe == '1D', lookbacks are in days on closed 1D bars.
    If timeframe == '4H', lookbacks are converted to 4H bars (days * 6) on closed 4H bars.
    """
    n_syms = len(symbols)
    precomp = {}
    for sym in symbols:
        sd = sym_data[sym]
        if timeframe == "1D":
            t_arr = sd["t1d_close"]
            c_arr = sd["c1d"]
            vol = realized_vol_series(c_arr, vol_window_days, 365.0)
            lbs = lookbacks_days
        else:
            t_arr = sd["t4_close"]
            c_arr = sd["c4"]
            vol = realized_vol_series(c_arr, vol_window_days * 6, 365.0 * 6.0)
            lbs = [d * 6 for d in lookbacks_days]
        precomp[sym] = (t_arr, c_arr, vol, lbs)

    def target_fn(sym: str, ts: int, equity: float):
        t_arr, c_arr, vol, lbs = precomp[sym]
        idx = bisect.bisect_right(t_arr, ts) - 1
        max_lb = max(lbs)
        if idx < max_lb or idx < 0:
            return 0, 0.0
        v = vol[idx]
        if np.isnan(v) or v <= 1e-6:
            return 0, 0.0

        c_now = c_arr[idx]
        # Multi-horizon or single-horizon TSMOM signal
        signals = []
        for lb in lbs:
            c_prev = c_arr[idx - lb]
            ret = c_now / c_prev - 1.0
            if deadband_vol > 0.0:
                # Scale deadband by sqrt(lb / 365) * v
                ann_scale = math.sqrt(lb / (365.0 if timeframe == "1D" else 365.0 * 6.0))
                thresh = deadband_vol * v * ann_scale
                if ret > thresh:
                    signals.append(1.0)
                elif ret < -thresh:
                    signals.append(-1.0)
                else:
                    signals.append(0.0)
            else:
                signals.append(1.0 if ret > 0 else (-1.0 if ret < 0 else 0.0))

        avg_sig = sum(signals) / len(signals)
        if avg_sig > 0:
            side = 1
        elif avg_sig < 0:
            side = 0 if long_only else -1
        else:
            side = 0

        if side == 0:
            return 0, 0.0

        # Inverse-vol position sizing (Barroso & Santa-Clara vol-scaling)
        # Per-coin base allocation = equity / n_syms
        # Scale by (target_ann_vol / realized_ann_vol) * abs(avg_sig)
        vol_scalar = min(target_ann_vol / v, max_coin_weight)
        notional = (equity / n_syms) * vol_scalar * abs(avg_sig)
        return side, notional

    return target_fn


def make_keltner_envelope_fn(
    sym_data: dict,
    symbols: list,
    ema_len: int = 20,
    band_mult: float = 1.5,
    exit_mode: str = "ema",  # "ema" or "opp_band" or "half_band"
    mode: str = "keltner",   # "keltner" (ATR) or "envelope" (realized vol)
    timeframe: str = "4H",
    target_ann_vol: float = 0.30,
    max_coin_weight: float = 1.5,
    long_only: bool = False,
):
    """
    Independent per-coin Keltner Channel / EMA-Envelope Vol-Managed Breakout.
    No BTC 4H lock.
    """
    n_syms = len(symbols)
    precomp = {}
    for sym in symbols:
        sd = sym_data[sym]
        if timeframe == "4H":
            t_arr = sd["t4_close"]
            h_arr, l_arr, c_arr = sd["h4"], sd["l4"], sd["c4"]
            vol_win = 20 * 6
            ann_fac = 365.0 * 6.0
        else:
            t_arr = sd["t1d_close"]
            h_arr, l_arr, c_arr = sd["h1d"], sd["l1d"], sd["c1d"]
            vol_win = 20
            ann_fac = 365.0

        ema = ema_series(c_arr, ema_len)
        atr = atr_series(h_arr, l_arr, c_arr, ema_len)
        vol = realized_vol_series(c_arr, vol_win, ann_fac)
        precomp[sym] = (t_arr, c_arr, ema, atr, vol)

    # Stateful per-symbol trend state (updated strictly chronologically on closed bars)
    state = {sym: {"side": 0, "last_idx": -1} for sym in symbols}

    def target_fn(sym: str, ts: int, equity: float):
        t_arr, c_arr, ema, atr, vol = precomp[sym]
        idx = bisect.bisect_right(t_arr, ts) - 1
        if idx < max(ema_len + 5, 30):
            return 0, 0.0

        st = state[sym]
        # Advance bar-by-bar from last_idx+1 to idx so state never skips a closed bar
        start_i = max(max(ema_len + 5, 30), st["last_idx"] + 1)
        cur_side = st["side"]

        for i in range(start_i, idx + 1):
            c = c_arr[i]
            e = ema[i]
            if mode == "keltner":
                width = band_mult * atr[i]
            else:
                v_bar = vol[i] / math.sqrt(365.0 * (6.0 if timeframe == "4H" else 1.0))
                if np.isnan(v_bar):
                    continue
                width = band_mult * v_bar * e

            upper = e + width
            lower = e - width

            if cur_side == 0:
                if c > upper:
                    cur_side = 1
                elif not long_only and c < lower:
                    cur_side = -1
            elif cur_side == 1:
                if exit_mode == "ema" and c < e:
                    cur_side = 0
                elif exit_mode == "half_band" and c < e - 0.5 * width:
                    cur_side = 0
                elif exit_mode == "opp_band" and c < lower:
                    cur_side = 0 if long_only else -1
            elif cur_side == -1:
                if exit_mode == "ema" and c > e:
                    cur_side = 0
                elif exit_mode == "half_band" and c > e + 0.5 * width:
                    cur_side = 0
                elif exit_mode == "opp_band" and c > upper:
                    cur_side = 1

        st["side"] = cur_side
        st["last_idx"] = idx

        if cur_side == 0:
            return 0, 0.0

        v = vol[idx]
        if np.isnan(v) or v <= 1e-6:
            return 0, 0.0

        vol_scalar = min(target_ann_vol / v, max_coin_weight)
        notional = (equity / n_syms) * vol_scalar
        return cur_side, notional

    return target_fn


def fmt_res(name: str, r: dict) -> str:
    return (
        f"{name:<48} | N={r['N']:>4} | WR={r['WR']:>5.1f}% | PF={r['PF']:>4.2f} | "
        f"Net=${r['NetUSD']:>+8.1f} ({r['NetPct']:>+6.1f}%) | MaxDD=${r['MaxDD']:>6.1f} ({r['MaxDDPct']:>5.1f}%) | "
        f"Sh={r['Sharpe']:>5.2f}"
    )


def passes_is(r: dict) -> bool:
    return r["PF"] >= 1.15 and r["N"] >= 250 and r["NetUSD"] > 0 and r["MaxDD"] < 1750.0


def main():
    master_ts, sym_data = prepare_data()
    print(f"Loaded {len(SYMBOLS_18)} symbols, {len(master_ts)} 1H bars.", flush=True)
    print(f"IS  range: 2021-12-20 -> 2024-07-01 UTC | Start Capital: ${START_CAPITAL:,.0f}", flush=True)
    print(f"OOS range: 2024-07-01 -> 2026-12-01 UTC | Exec: 1H Open + 0.05% slip + 0.05% fee\n", flush=True)

    candidates = []

    # =========================================================================
    # (a) Classic TSMOM across 18 coins (7d/14d/21d/30d, inverse-vol sizing)
    # =========================================================================
    for lb in [7, 14, 21, 30]:
        candidates.append((
            f"(a) TSMOM-18 L/S 1D lb={lb}d tv=0.35",
            SYMBOLS_18, 24, 2.5,
            lambda lb=lb: make_tsmom_fn(sym_data, SYMBOLS_18, [lb], 20, 0.35, "1D", False, 0.0, 2.0),
        ))
    candidates.append((
        "(a) TSMOM-18 L/S 1D Blend[7,14,21,30] tv=0.35",
        SYMBOLS_18, 24, 2.5,
        lambda: make_tsmom_fn(sym_data, SYMBOLS_18, [7, 14, 21, 30], 20, 0.35, "1D", False, 0.0, 2.0),
    ))
    candidates.append((
        "(a) TSMOM-18 LongOnly 1D Blend[7,14,21,30] tv=0.35",
        SYMBOLS_18, 24, 2.5,
        lambda: make_tsmom_fn(sym_data, SYMBOLS_18, [7, 14, 21, 30], 20, 0.35, "1D", True, 0.0, 2.0),
    ))
    candidates.append((
        "(a) TSMOM-18 L/S 4H Blend[7,14,21,30] db=0.25",
        SYMBOLS_18, 4, 2.5,
        lambda: make_tsmom_fn(sym_data, SYMBOLS_18, [7, 14, 21, 30], 20, 0.35, "4H", False, 0.25, 2.0),
    ))
    candidates.append((
        "(a) TSMOM-18 L/S 1D Blend[7,14,21,30] db=0.30",
        SYMBOLS_18, 24, 2.5,
        lambda: make_tsmom_fn(sym_data, SYMBOLS_18, [7, 14, 21, 30], 20, 0.35, "1D", False, 0.30, 2.0),
    ))

    # =========================================================================
    # (b) TSMOM on Top-5 liquid majors (BTC, ETH, SOL, BNB, XRP) with vol-targeting
    # =========================================================================
    for lb in [7, 14, 21, 30]:
        candidates.append((
            f"(b) TSMOM-Top5 L/S 4H lb={lb}d tv=0.35",
            SYMBOLS_TOP5, 4, 2.0,
            lambda lb=lb: make_tsmom_fn(sym_data, SYMBOLS_TOP5, [lb], 20, 0.35, "4H", False, 0.0, 2.0),
        ))
    candidates.append((
        "(b) TSMOM-Top5 L/S 4H Blend[7,14,21,30] tv=0.35",
        SYMBOLS_TOP5, 4, 2.0,
        lambda: make_tsmom_fn(sym_data, SYMBOLS_TOP5, [7, 14, 21, 30], 20, 0.35, "4H", False, 0.0, 2.0),
    ))
    candidates.append((
        "(b) TSMOM-Top5 L/S 1D Blend[7,14,21,30] tv=0.35",
        SYMBOLS_TOP5, 24, 2.0,
        lambda: make_tsmom_fn(sym_data, SYMBOLS_TOP5, [7, 14, 21, 30], 20, 0.35, "1D", False, 0.0, 2.0),
    ))
    candidates.append((
        "(b) TSMOM-Top5 LongOnly 4H Blend[7,14,21,30]",
        SYMBOLS_TOP5, 4, 2.0,
        lambda: make_tsmom_fn(sym_data, SYMBOLS_TOP5, [7, 14, 21, 30], 20, 0.35, "4H", True, 0.0, 2.0),
    ))

    # =========================================================================
    # (c) Keltner Channel / EMA-Envelope Vol-Managed Breakout across 18 coins
    # =========================================================================
    for tf, ev_h in [("4H", 4), ("1D", 24)]:
        for ema_len, mult, ex in [(20, 1.5, "ema"), (20, 2.0, "ema"), (30, 1.5, "ema"), (20, 1.5, "opp_band")]:
            candidates.append((
                f"(c) Keltner-18 {tf} e={ema_len} k={mult} ex={ex}",
                SYMBOLS_18, ev_h, 2.5,
                lambda tf=tf, ema_len=ema_len, mult=mult, ex=ex: make_keltner_envelope_fn(
                    sym_data, SYMBOLS_18, ema_len, mult, ex, "keltner", tf, 0.35, 2.0, False
                ),
            ))
        candidates.append((
            f"(c) Envelope-18 {tf} e=20 k=1.5 ex=ema",
            SYMBOLS_18, ev_h, 2.5,
            lambda tf=tf: make_keltner_envelope_fn(
                sym_data, SYMBOLS_18, 20, 1.5, "ema", "envelope", tf, 0.35, 2.0, False
            ),
        ))
        candidates.append((
            f"(c) Keltner-18 {tf} LongOnly e=20 k=1.5 ex=ema",
            SYMBOLS_18, ev_h, 2.5,
            lambda tf=tf: make_keltner_envelope_fn(
                sym_data, SYMBOLS_18, 20, 1.5, "ema", "keltner", tf, 0.35, 2.0, True
            ),
        ))

    print("=== IN-SAMPLE RESULTS (ts < 2024-07-01 UTC) ===", flush=True)
    passing = []
    for name, syms, ev_h, max_lev, fn_builder in candidates:
        res_is = run_portfolio_sim(
            master_ts, sym_data, syms, fn_builder(),
            IS_START_TS, SPLIT_TS, eval_every_hours=ev_h, max_gross_leverage=max_lev,
        )
        ok = passes_is(res_is)
        tag = " [PASS]" if ok else ""
        print(fmt_res(name, res_is) + tag, flush=True)
        if ok:
            passing.append((name, syms, ev_h, max_lev, fn_builder, res_is))

    print(f"\nIS Qualifying Candidates (PF>=1.15, N>=250, Net>0, MaxDD<$1,750): {len(passing)}/{len(candidates)}", flush=True)

    if passing:
        print("\n=== OUT-OF-SAMPLE CHECK (2024-07-01 -> 2026-12-01 UTC, ONE CHECK) ===", flush=True)
        for name, syms, ev_h, max_lev, fn_builder, _ in passing:
            res_oos = run_portfolio_sim(
                master_ts, sym_data, syms, fn_builder(),
                SPLIT_TS, int(master_ts[-1]) + 1, eval_every_hours=ev_h, max_gross_leverage=max_lev,
            )
            print(fmt_res(name, res_oos), flush=True)
    else:
        print("\nNo candidate met all IS criteria; OOS check skipped per strict rules.", flush=True)


if __name__ == "__main__":
    main()
