"""
Cross-Sectional Residual Momentum & Volatility-Managed CS Momentum/Reversal Backtest
===================================================================================
Data: cache_5y_18syms.pkl via backtest_5y.load_or_download()
Strict Rules:
  - Zero lookahead: signals computed strictly from closed 1H candles (close_time <= ts)
  - Execution at `open` of 1H bar `ts`
  - 0.05% slippage + 0.05% taker fee on entry AND exit (~0.20% round-trip)
  - Fixed $5,000 starting capital (non-compounding $5,000 notional base)
  - Strict IS/OOS split:
      IS : ts < 2024-07-01 00:00:00 UTC
      OOS: ts >= 2024-07-01 00:00:00 UTC
  - Only if an IS candidate achieves PF >= 1.15, N >= 250, Net > 0, MaxDD < $1,750,
    run ONE OOS check on 2024-07-01 -> 2026-12.
"""

import datetime
import sys
from pathlib import Path
import numpy as np

SCRATCH_SRC = Path(r"C:\Users\Admin\.gemini\antigravity\brain\892fef53-13ba-4f16-b79f-a9e279f40774\scratch")
sys.path.insert(0, str(SCRATCH_SRC))
import backtest_5y  # noqa: E402

SLIPPAGE = 0.0005
TAKER_FEE = 0.0005
CAPITAL = 5000.0
HOUR_MS = 3_600_000

IS_END_MS = int(datetime.datetime(2024, 7, 1, 0, 0, 0, tzinfo=datetime.timezone.utc).timestamp() * 1000)

# IS acceptance criteria
MIN_PF = 1.15
MIN_N = 250
MAX_DD = 1750.0


def build_aligned_grid(data_1h, idx_1h):
    """Align all symbols onto BTCUSDT's 1H open_time grid."""
    btc_ts = idx_1h["BTCUSDT"][0]
    t0, t1 = btc_ts[0], btc_ts[-1]
    grid_ts = np.arange(t0, t1 + HOUR_MS, HOUR_MS, dtype=np.int64)
    T = len(grid_ts)
    syms = list(data_1h.keys())
    alts = [s for s in syms if s != "BTCUSDT"]
    S = len(alts)

    btc_open = np.full(T, np.nan, dtype=np.float64)
    btc_close = np.full(T, np.nan, dtype=np.float64)
    alt_open = np.full((T, S), np.nan, dtype=np.float64)
    alt_close = np.full((T, S), np.nan, dtype=np.float64)

    ts_to_i = {int(ts): i for i, ts in enumerate(grid_ts)}

    for ts_key, bar in data_1h["BTCUSDT"].items():
        idx = ts_to_i.get(int(ts_key))
        if idx is not None:
            btc_open[idx] = float(bar[1])
            btc_close[idx] = float(bar[4])

    for j, sym in enumerate(alts):
        for ts_key, bar in data_1h[sym].items():
            idx = ts_to_i.get(int(ts_key))
            if idx is not None:
                alt_open[idx, j] = float(bar[1])
                alt_close[idx, j] = float(bar[4])

    # 1H simple returns: ret[t] = close[t] / close[t-1] - 1
    btc_ret = np.full(T, np.nan, dtype=np.float64)
    btc_ret[1:] = btc_close[1:] / btc_close[:-1] - 1.0

    alt_ret = np.full((T, S), np.nan, dtype=np.float64)
    alt_ret[1:] = alt_close[1:] / alt_close[:-1] - 1.0

    return grid_ts, alts, btc_open, btc_close, btc_ret, alt_open, alt_close, alt_ret


def compute_residual_scores(alt_ret, btc_ret, t_idx, lookback_h):
    """
    Compute rolling OLS beta to BTC and residual momentum / vol-scaled residual momentum
    using strictly closed bars [t_idx - lookback_h, t_idx - 1].
    At decision bar `t_idx` (timestamp ts), bar `t_idx - 1` has close_time = ts - 1 <= ts.
    """
    start = t_idx - lookback_h
    end = t_idx  # exclusive
    if start < 1:
        return None, None, None

    r_btc = btc_ret[start:end]
    if np.any(np.isnan(r_btc)):
        return None, None, None

    r_alts = alt_ret[start:end, :]  # shape (lookback_h, S)
    valid = ~np.any(np.isnan(r_alts), axis=0)

    var_btc = np.var(r_btc)
    if var_btc <= 1e-16:
        return None, None, None

    r_btc_dm = r_btc - np.mean(r_btc)

    resid_cum = np.full(r_alts.shape[1], np.nan, dtype=np.float64)
    resid_vol_scaled = np.full(r_alts.shape[1], np.nan, dtype=np.float64)
    resid_vol = np.full(r_alts.shape[1], np.nan, dtype=np.float64)

    for j in np.where(valid)[0]:
        rj = r_alts[:, j]
        rj_dm = rj - np.mean(rj)
        cov = np.mean(rj_dm * r_btc_dm)
        beta = cov / var_btc
        eps = rj - beta * r_btc
        cum_e = np.sum(eps)
        std_e = np.std(eps)
        resid_cum[j] = cum_e
        resid_vol[j] = std_e
        if std_e > 1e-12:
            resid_vol_scaled[j] = cum_e / (std_e * np.sqrt(lookback_h))

    return resid_cum, resid_vol_scaled, resid_vol


def compute_raw_returns(alt_close, t_idx, lookback_h):
    """
    Raw return over lookback_h closed bars:
    close[t_idx - 1] / close[t_idx - 1 - lookback_h] - 1
    """
    i_end = t_idx - 1
    i_start = t_idx - 1 - lookback_h
    if i_start < 0:
        return None
    c_end = alt_close[i_end]
    c_start = alt_close[i_start]
    valid = (~np.isnan(c_end)) & (~np.isnan(c_start)) & (c_start > 0)
    out = np.full(alt_close.shape[1], np.nan, dtype=np.float64)
    out[valid] = c_end[valid] / c_start[valid] - 1.0
    return out


def run_cs_strategy(
    grid_ts,
    alt_open,
    alt_close,
    alt_ret,
    btc_ret,
    strategy_type,
    lookback_h,
    hold_h,
    top_k,
    t_start_idx,
    t_end_idx,
    inv_vol_weight=False,
):
    """
    Non-overlapping rebalance every `hold_h` hours from `t_start_idx` to `t_end_idx`.
    Entry at open[t], exit at open[t + hold_h].
    Requires t + hold_h <= t_end_idx so IS never touches OOS data.
    """
    trades_pnl = []
    rebal_pnls = []
    rebal_ts = []

    t = t_start_idx
    while t + hold_h <= t_end_idx:
        # Compute signal strictly from closed bars < t
        if strategy_type == "resid_mom":
            score, _, rvol = compute_residual_scores(alt_ret, btc_ret, t, lookback_h)
            long_top = True
        elif strategy_type == "vol_resid_mom":
            _, score, rvol = compute_residual_scores(alt_ret, btc_ret, t, lookback_h)
            long_top = True
        elif strategy_type == "cs_reversal":
            score = compute_raw_returns(alt_close, t, lookback_h)
            rvol = None
            long_top = False  # Short Top-K winners, Long Bottom-K losers
        elif strategy_type == "resid_reversal":
            score, _, rvol = compute_residual_scores(alt_ret, btc_ret, t, lookback_h)
            long_top = False
        else:
            raise ValueError(strategy_type)

        if score is None:
            t += hold_h
            continue

        # Must also have valid entry open[t] and exit open[t + hold_h]
        p_in = alt_open[t]
        p_out = alt_open[t + hold_h]
        valid = (~np.isnan(score)) & (~np.isnan(p_in)) & (~np.isnan(p_out)) & (p_in > 0) & (p_out > 0)
        if inv_vol_weight and rvol is not None:
            valid = valid & (~np.isnan(rvol)) & (rvol > 1e-12)

        valid_idx = np.where(valid)[0]
        if len(valid_idx) < 2 * top_k:
            t += hold_h
            continue

        # Rank valid symbols ascending
        order = valid_idx[np.argsort(score[valid_idx])]
        bottom_idx = order[:top_k]
        top_idx = order[-top_k:]

        if long_top:
            longs, shorts = top_idx, bottom_idx
        else:
            longs, shorts = bottom_idx, top_idx

        # Position sizing: fixed $5,000 total gross capital ($2,500 Long / $2,500 Short)
        if inv_vol_weight and rvol is not None:
            w_l = 1.0 / rvol[longs]
            w_l = (CAPITAL * 0.5) * (w_l / np.sum(w_l))
            w_s = 1.0 / rvol[shorts]
            w_s = (CAPITAL * 0.5) * (w_s / np.sum(w_s))
        else:
            w_l = np.full(top_k, (CAPITAL * 0.5) / top_k)
            w_s = np.full(top_k, (CAPITAL * 0.5) / top_k)

        period_net = 0.0
        for idx_arr, weights, side in [(longs, w_l, 1), (shorts, w_s, -1)]:
            for j, notional in zip(idx_arr, weights):
                entry_raw = p_in[j]
                exit_raw = p_out[j]
                if side == 1:
                    entry_fill = entry_raw * (1.0 + SLIPPAGE)
                    exit_fill = exit_raw * (1.0 - SLIPPAGE)
                    gross_ret = exit_fill / entry_fill - 1.0
                else:
                    entry_fill = entry_raw * (1.0 - SLIPPAGE)
                    exit_fill = exit_raw * (1.0 + SLIPPAGE)
                    gross_ret = 1.0 - exit_fill / entry_fill

                gross_usd = notional * gross_ret
                exit_notional = notional * (exit_fill / entry_fill)
                fee_usd = (notional + exit_notional) * TAKER_FEE
                net_usd = gross_usd - fee_usd
                trades_pnl.append(net_usd)
                period_net += net_usd

        rebal_pnls.append(period_net)
        rebal_ts.append(int(grid_ts[t]))
        t += hold_h

    return summarize_results(trades_pnl, rebal_pnls, rebal_ts, hold_h)


def summarize_results(trades_pnl, rebal_pnls, rebal_ts, hold_h):
    n = len(trades_pnl)
    if n == 0:
        return {"N": 0, "Net": 0.0, "PF": 0.0, "WR": 0.0, "MaxDD": 0.0, "Sharpe": 0.0, "AvgTrade": 0.0}

    arr = np.array(trades_pnl, dtype=np.float64)
    net = float(np.sum(arr))
    wins = arr[arr > 0]
    losses = arr[arr < 0]
    gross_win = float(np.sum(wins)) if len(wins) else 0.0
    gross_loss = float(-np.sum(losses)) if len(losses) else 0.0
    pf = (gross_win / gross_loss) if gross_loss > 0 else (99.0 if gross_win > 0 else 0.0)
    wr = float(np.mean(arr > 0) * 100.0)

    # MaxDD on rebalance-level equity curve
    eq = CAPITAL + np.cumsum(np.array(rebal_pnls, dtype=np.float64))
    eq_with_start = np.concatenate([[CAPITAL], eq])
    peak = np.maximum.accumulate(eq_with_start)
    dd = peak - eq_with_start
    max_dd = float(np.max(dd))

    # Annualized Sharpe from rebalance returns
    r_arr = np.array(rebal_pnls, dtype=np.float64) / CAPITAL
    periods_per_year = (365.0 * 24.0) / hold_h
    std_r = float(np.std(r_arr, ddof=1)) if len(r_arr) > 1 else 0.0
    sharpe = (float(np.mean(r_arr)) / std_r * np.sqrt(periods_per_year)) if std_r > 1e-12 else 0.0

    return {
        "N": n,
        "Rebals": len(rebal_pnls),
        "Net": net,
        "PF": pf,
        "WR": wr,
        "MaxDD": max_dd,
        "Sharpe": sharpe,
        "AvgTrade": net / n,
    }


def passes_is(m):
    return m["PF"] >= MIN_PF and m["N"] >= MIN_N and m["Net"] > 0.0 and m["MaxDD"] < MAX_DD


def main():
    data_1h, idx_1h, _, _, _ = backtest_5y.load_or_download()
    grid_ts, alts, btc_open, btc_close, btc_ret, alt_open, alt_close, alt_ret = build_aligned_grid(data_1h, idx_1h)

    is_end_idx = int(np.searchsorted(grid_ts, IS_END_MS, side="left"))
    oos_start_idx = is_end_idx
    oos_end_idx = len(grid_ts) - 1

    t0_dt = datetime.datetime.fromtimestamp(grid_ts[0] / 1000, datetime.timezone.utc).strftime("%Y-%m-%d %H:%M")
    is_dt = datetime.datetime.fromtimestamp(grid_ts[is_end_idx] / 1000, datetime.timezone.utc).strftime("%Y-%m-%d %H:%M")
    t1_dt = datetime.datetime.fromtimestamp(grid_ts[oos_end_idx] / 1000, datetime.timezone.utc).strftime("%Y-%m-%d %H:%M")

    print("=" * 96)
    print(f"Grid: {t0_dt} -> {t1_dt} ({len(grid_ts)} 1H bars) | Alts: {len(alts)} | Capital: ${CAPITAL:,.0f}")
    print(f"IS  : {t0_dt} -> {is_dt} (idx 0..{is_end_idx})")
    print(f"OOS : {is_dt} -> {t1_dt} (idx {oos_start_idx}..{oos_end_idx})")
    print(f"Costs: {SLIPPAGE*100:.2f}% slip + {TAKER_FEE*100:.2f}% fee per side ({(SLIPPAGE+TAKER_FEE)*200:.2f}% RT)")
    print(f"IS Gate: PF >= {MIN_PF}, N >= {MIN_N}, Net > $0, MaxDD < ${MAX_DD:,.0f}")
    print("=" * 96)

    configs = []
    # (a) Residual Momentum: 7d/14d/21d lookback, 3d/7d hold, K=2,3,4
    for lb_d in [7, 14, 21]:
        for hold_d in [3, 7]:
            for k in [2, 3, 4]:
                configs.append(("resid_mom", lb_d * 24, hold_d * 24, k, False, f"ResidMom_L{lb_d}d_H{hold_d}d_K{k}"))

    # (b) Volatility-Scaled Residual Momentum (score = resid_ret / resid_vol) + inv-vol weighting
    for lb_d in [7, 14, 21]:
        for hold_d in [3, 7]:
            for k in [2, 3, 4]:
                configs.append(("vol_resid_mom", lb_d * 24, hold_d * 24, k, False, f"VolResidMom_EQ_L{lb_d}d_H{hold_d}d_K{k}"))
                configs.append(("vol_resid_mom", lb_d * 24, hold_d * 24, k, True,  f"VolResidMom_IV_L{lb_d}d_H{hold_d}d_K{k}"))

    # (c) Short-term 24h-72h Cross-Sectional Reversal (Short Top-K winners / Long Bottom-K losers)
    for lb_h in [24, 48, 72]:
        for hold_h in [24, 48, 72]:
            for k in [2, 3, 4]:
                configs.append(("cs_reversal", lb_h, hold_h, k, False, f"CSRev_L{lb_h}h_H{hold_h}h_K{k}"))
                configs.append(("resid_reversal", lb_h, hold_h, k, False, f"ResidRev_L{lb_h}h_H{hold_h}h_K{k}"))

    print("\n--- IN-SAMPLE RESULTS (ts < 2024-07-01 UTC) ---")
    print(f"{'Name':<30} | {'N':>5} | {'Net($)':>9} | {'PF':>5} | {'WR%':>5} | {'MaxDD($)':>8} | {'Sharpe':>6} | {'Pass'}")
    print("-" * 96)

    passing = []
    for stype, lb_h, hold_h, k, ivw, name in configs:
        start_idx = max(504 + 1, lb_h + 1)  # common warmup or lb_h + 1
        m = run_cs_strategy(
            grid_ts, alt_open, alt_close, alt_ret, btc_ret,
            stype, lb_h, hold_h, k, start_idx, is_end_idx, inv_vol_weight=ivw
        )
        ok = passes_is(m)
        flag = "PASS" if ok else ""
        print(
            f"{name:<30} | {m['N']:>5} | {m['Net']:>9.2f} | {m['PF']:>5.2f} | "
            f"{m['WR']:>5.1f} | {m['MaxDD']:>8.2f} | {m['Sharpe']:>6.2f} | {flag}"
        )
        if ok:
            passing.append((m["Sharpe"], stype, lb_h, hold_h, k, ivw, name, m))

    print("\n" + "=" * 96)
    print(f"IS Passing Candidates: {len(passing)} / {len(configs)}")

    if not passing:
        print("NO candidate passed all IS criteria (PF >= 1.15, N >= 250, Net > 0, MaxDD < $1,750).")
        print("Strict IS/OOS protocol: OOS test is NOT run.")
        return

    # Sort passing candidates by IS Sharpe descending and run ONE OOS check on the best candidate
    passing.sort(key=lambda x: x[0], reverse=True)
    _, stype, lb_h, hold_h, k, ivw, name, is_m = passing[0]
    print(f"\nSelected Top IS Candidate (by Sharpe): {name}")
    print(f"  IS : N={is_m['N']}, Net=${is_m['Net']:.2f}, PF={is_m['PF']:.2f}, WR={is_m['WR']:.1f}%, MaxDD=${is_m['MaxDD']:.2f}, Sharpe={is_m['Sharpe']:.2f}")

    oos_m = run_cs_strategy(
        grid_ts, alt_open, alt_close, alt_ret, btc_ret,
        stype, lb_h, hold_h, k, oos_start_idx, oos_end_idx, inv_vol_weight=ivw
    )
    print(f"  OOS: N={oos_m['N']}, Net=${oos_m['Net']:.2f}, PF={oos_m['PF']:.2f}, WR={oos_m['WR']:.1f}%, MaxDD=${oos_m['MaxDD']:.2f}, Sharpe={oos_m['Sharpe']:.2f}")
    print("=" * 96)


if __name__ == "__main__":
    main()
