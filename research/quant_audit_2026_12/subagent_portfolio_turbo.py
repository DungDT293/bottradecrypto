"""
Higher-Leverage / Portfolio-Blended Volatility-Managed Momentum Backtest
======================================================================
Combines:
  1. TSMOM-Top5 (4H Blend[7,14,21,30], inverse-vol sizing)
  2. Keltner-18 4H (EMA=20, k=1.5*ATR, exit=EMA, inverse-vol sizing)
  3. Donchian20-18 4H (20-bar breakout / 10-bar exit, inverse-vol sizing)

Tests tv = 0.50, 0.70, 0.90 with max_gross_leverage = 3.0 on cache_5y_18syms.pkl.

Strict Rules:
- Reuses subagent_tsmom_vol.py simulator logic (zero lookahead, 0.05% slip + 0.05% taker fee per side, MTM 1H MaxDD, $5,000 start).
- Strict IS/OOS split:
    IS  : ts < 2024-07-01 00:00:00 UTC
    Qualifying criteria on IS: Net > 0, PF >= 1.25, Sharpe >= 1.15, MaxDD% <= 30.0%
    OOS : 2024-07-01 -> 2026-12 (ONE check for qualifying portfolios only)
    Full 5Y + Yearly PnL (2022..2026) + CAGR for qualifying portfolios.
"""

import bisect
import datetime
import math
import sys
from pathlib import Path

import numpy as np

CUR_SCRATCH = Path(r"C:\Users\Admin\.gemini\antigravity\brain\b36a7952-7554-4de1-b206-08e4a3e6f1f3\scratch")
sys.path.insert(0, str(CUR_SCRATCH))

import subagent_tsmom_vol as base  # noqa: E402

START_CAPITAL = base.START_CAPITAL
SLIPPAGE = base.SLIPPAGE
TAKER_FEE = base.TAKER_FEE
SPLIT_TS = base.SPLIT_TS
IS_START_TS = base.IS_START_TS
SYMBOLS_18 = base.SYMBOLS_18
SYMBOLS_TOP5 = base.SYMBOLS_TOP5


def make_donchian_fn(
    sym_data: dict,
    symbols: list,
    entry_len: int = 20,
    exit_len: int = 10,
    timeframe: str = "4H",
    target_ann_vol: float = 0.50,
    max_coin_weight: float = 3.0,
    long_only: bool = False,
):
    """
    Zero-lookahead Donchian Channel Breakout with inverse-vol sizing.
    Uses strictly prior `entry_len` / `exit_len` closed bars [i - len : i] vs close[i].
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

        vol = base.realized_vol_series(c_arr, vol_win, ann_fac)
        precomp[sym] = (t_arr, h_arr, l_arr, c_arr, vol)

    state = {sym: {"side": 0, "last_idx": -1} for sym in symbols}
    min_bars = max(entry_len + 5, 30)

    def target_fn(sym: str, ts: int, equity: float):
        if sym not in precomp:
            return 0, 0.0
        t_arr, h_arr, l_arr, c_arr, vol = precomp[sym]
        idx = bisect.bisect_right(t_arr, ts) - 1
        if idx < min_bars:
            return 0, 0.0

        st = state[sym]
        start_i = max(min_bars, st["last_idx"] + 1)
        cur_side = st["side"]

        for i in range(start_i, idx + 1):
            c = c_arr[i]
            upper_entry = np.max(h_arr[i - entry_len:i])
            lower_entry = np.min(l_arr[i - entry_len:i])
            upper_exit = np.max(h_arr[i - exit_len:i])
            lower_exit = np.min(l_arr[i - exit_len:i])

            if cur_side == 0:
                if c > upper_entry:
                    cur_side = 1
                elif not long_only and c < lower_entry:
                    cur_side = -1
            elif cur_side == 1:
                if not long_only and c < lower_entry:
                    cur_side = -1
                elif c < lower_exit:
                    cur_side = 0
            elif cur_side == -1:
                if c > upper_entry:
                    cur_side = 1
                elif c > upper_exit:
                    cur_side = 0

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


def make_blended_fn(components: list):
    """
    Combines multiple (weight, allowed_syms_set, target_fn) components into a single netted target_fn.
    Netting signed notionals per symbol before execution avoids paying fees on opposing legs.
    """
    def target_fn(sym: str, ts: int, equity: float):
        net_signed = 0.0
        for weight, allowed_syms, fn in components:
            if sym not in allowed_syms:
                continue
            side, notional = fn(sym, ts, equity)
            if side != 0 and notional > 0:
                net_signed += weight * side * notional
        if abs(net_signed) < 1e-6:
            return 0, 0.0
        return (1 if net_signed > 0 else -1), abs(net_signed)

    return target_fn


def run_sim_with_metrics(
    master_ts: np.ndarray,
    sym_data: dict,
    symbols: list,
    target_fn,
    ts_start: int,
    ts_end: int,
    eval_every_hours: int = 4,
    max_gross_leverage: float = 3.0,
    rebalance_threshold: float = 0.25,
):
    """
    Exact replica of subagent_tsmom_vol.run_portfolio_sim that also returns
    CAGR and hourly MTM equity series for yearly PnL breakdown.
    """
    mask = (master_ts >= ts_start) & (master_ts < ts_end)
    sim_ts = master_ts[mask]

    equity = START_CAPITAL
    peak_mtm = START_CAPITAL
    max_dd = 0.0
    max_dd_pct = 0.0

    positions = {}
    closed_trades = []
    hourly_equity = []

    for idx_b, ts in enumerate(sim_ts):
        ts_int = int(ts)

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
                    elif rebalance_threshold > 0 and cur_not > 0:
                        rel_diff = abs(des_not - cur_not) / cur_not
                        if rel_diff >= rebalance_threshold:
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
                                    frac = trim_qty / cur["qty"]
                                    trim_entry_fee = cur["entry_fee"] * frac
                                    exit_px = open_px * (1.0 - SLIPPAGE) if cur_side == 1 else open_px * (1.0 + SLIPPAGE)
                                    gross_pnl = trim_qty * (exit_px - cur["entry_px"]) * cur_side
                                    exit_fee = (trim_qty * exit_px) * TAKER_FEE
                                    net_delta = gross_pnl - exit_fee
                                    equity += net_delta
                                    cur["entry_fee"] -= trim_entry_fee
                                    cur["qty"] -= trim_qty
                                    closed_trades.append({
                                        "symbol": sym,
                                        "side": cur_side,
                                        "pnl": net_delta - trim_entry_fee,
                                        "open_ts": cur["open_ts"],
                                        "close_ts": ts_int,
                                    })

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

    eq_arr = np.array(hourly_equity, dtype=np.float64)
    daily_eq = eq_arr[::24]
    if len(daily_eq) > 2:
        d_ret = np.diff(daily_eq) / np.maximum(daily_eq[:-1], 1e-9)
        sharpe = (np.mean(d_ret) / np.std(d_ret, ddof=1) * math.sqrt(365.0)) if np.std(d_ret, ddof=1) > 0 else 0.0
    else:
        sharpe = 0.0

    years = max((int(sim_ts[-1]) - int(sim_ts[0])) / (365.25 * 86400.0 * 1000.0), 1e-6)
    cagr_pct = ((max(equity, 1e-9) / START_CAPITAL) ** (1.0 / years) - 1.0) * 100.0 if equity > 0 else -100.0

    return {
        "N": n_trades,
        "WR": wr,
        "PF": pf,
        "NetUSD": net_usd,
        "NetPct": net_pct,
        "CAGR": cagr_pct,
        "MaxDD": max_dd,
        "MaxDDPct": max_dd_pct,
        "Sharpe": sharpe,
        "EndEq": equity,
        "sim_ts": sim_ts,
        "hourly_equity": eq_arr,
    }


def compute_yearly_breakdown(sim_ts: np.ndarray, hourly_equity: np.ndarray) -> list:
    years_out = []
    ts_dt = [datetime.datetime.fromtimestamp(int(t) / 1000.0, tz=datetime.timezone.utc).year for t in sim_ts]
    ts_yr = np.array(ts_dt, dtype=np.int32)
    prev_end_eq = START_CAPITAL
    for yr in [2022, 2023, 2024, 2025, 2026]:
        idx = np.where(ts_yr == yr)[0]
        if len(idx) == 0:
            continue
        start_eq = prev_end_eq
        end_eq = float(hourly_equity[idx[-1]])
        pnl_usd = end_eq - start_eq
        ret_pct = (end_eq / start_eq - 1.0) * 100.0 if start_eq > 0 else 0.0

        # Intra-year MaxDD%
        yr_eq = hourly_equity[idx]
        peaks = np.maximum.accumulate(yr_eq)
        dds = (peaks - yr_eq) / np.maximum(peaks, 1e-9) * 100.0
        yr_dd_pct = float(np.max(dds)) if len(dds) > 0 else 0.0

        years_out.append({
            "year": yr,
            "start_eq": start_eq,
            "end_eq": end_eq,
            "pnl_usd": pnl_usd,
            "ret_pct": ret_pct,
            "max_dd_pct": yr_dd_pct,
        })
        prev_end_eq = end_eq
    return years_out


def fmt_res(name: str, r: dict) -> str:
    return (
        f"{name:<48} | N={r['N']:>4} | WR={r['WR']:>5.1f}% | PF={r['PF']:>4.2f} | "
        f"Net=${r['NetUSD']:>+9.1f} ({r['NetPct']:>+6.1f}%) | CAGR={r['CAGR']:>+5.1f}% | "
        f"MaxDD={r['MaxDDPct']:>5.1f}% (${r['MaxDD']:>7.1f}) | Sh={r['Sharpe']:>5.2f}"
    )


def passes_is(r: dict) -> bool:
    return (
        r["NetUSD"] > 0
        and r["PF"] >= 1.25
        and r["Sharpe"] >= 1.15
        and r["MaxDDPct"] <= 30.0
    )


def main():
    master_ts, sym_data = base.prepare_data()
    print(f"Loaded {len(SYMBOLS_18)} symbols, {len(master_ts)} 1H bars.", flush=True)
    print(f"IS  range: 2021-12-20 -> 2024-07-01 UTC | Start Capital: ${START_CAPITAL:,.0f}", flush=True)
    print(f"OOS range: 2024-07-01 -> 2026-12-01 UTC | Exec: 1H Open + 0.05% slip + 0.05% fee | max_gross=3.0", flush=True)
    print("IS Qualification: Net > 0, PF >= 1.25, Sharpe >= 1.15, MaxDD% <= 30.0%\n", flush=True)

    candidates = []

    # 1. Individual Engine Baselines at tv = 0.50, 0.70, 0.90 (max_gross = 3.0)
    for tv in [0.50, 0.70, 0.90]:
        candidates.append((
            f"TSMOM-Top5 4H tv={tv:.2f} mg=3.0",
            SYMBOLS_TOP5, 4, 3.0, 0.0,
            lambda tv=tv: base.make_tsmom_fn(sym_data, SYMBOLS_TOP5, [7, 14, 21, 30], 20, tv, "4H", False, 0.0, 3.0),
        ))
        candidates.append((
            f"Keltner-18 4H tv={tv:.2f} mg=3.0",
            SYMBOLS_18, 4, 3.0, 0.0,
            lambda tv=tv: base.make_keltner_envelope_fn(sym_data, SYMBOLS_18, 20, 1.5, "ema", "keltner", "4H", tv, 3.0, False),
        ))
        candidates.append((
            f"Donchian20-18 4H (20/10) tv={tv:.2f} mg=3.0",
            SYMBOLS_18, 4, 3.0, 0.0,
            lambda tv=tv: make_donchian_fn(sym_data, SYMBOLS_18, 20, 10, "4H", tv, 3.0, False),
        ))

    top5_set = set(SYMBOLS_TOP5)
    all18_set = set(SYMBOLS_18)

    # 2. Blended Portfolios at tv = 0.50, 0.70, 0.90 (max_gross = 3.0, reb=0.25)
    for tv in [0.50, 0.70, 0.90]:
        # Equal 1/3 each: TSMOM-Top5 + Keltner-18 4H + Donchian20-18 4H
        candidates.append((
            f"Blend-3 Eq(1/3,1/3,1/3) tv={tv:.2f} mg=3.0",
            SYMBOLS_18, 4, 3.0, 0.25,
            lambda tv=tv: make_blended_fn([
                (1.0 / 3.0, top5_set, base.make_tsmom_fn(sym_data, SYMBOLS_TOP5, [7, 14, 21, 30], 20, tv, "4H", False, 0.0, 3.0)),
                (1.0 / 3.0, all18_set, base.make_keltner_envelope_fn(sym_data, SYMBOLS_18, 20, 1.5, "ema", "keltner", "4H", tv, 3.0, False)),
                (1.0 / 3.0, all18_set, make_donchian_fn(sym_data, SYMBOLS_18, 20, 10, "4H", tv, 3.0, False)),
            ]),
        ))
        # Tilt: 0.40 TSMOM-Top5 + 0.30 Keltner-18 + 0.30 Donchian20-18
        candidates.append((
            f"Blend-3 Tilt(40/30/30) tv={tv:.2f} mg=3.0",
            SYMBOLS_18, 4, 3.0, 0.25,
            lambda tv=tv: make_blended_fn([
                (0.40, top5_set, base.make_tsmom_fn(sym_data, SYMBOLS_TOP5, [7, 14, 21, 30], 20, tv, "4H", False, 0.0, 3.0)),
                (0.30, all18_set, base.make_keltner_envelope_fn(sym_data, SYMBOLS_18, 20, 1.5, "ema", "keltner", "4H", tv, 3.0, False)),
                (0.30, all18_set, make_donchian_fn(sym_data, SYMBOLS_18, 20, 10, "4H", tv, 3.0, False)),
            ]),
        ))
        # 2-Way: 0.50 TSMOM-Top5 + 0.50 Keltner-18 4H
        candidates.append((
            f"Blend-2 (50TSMOM/50Kelt) tv={tv:.2f} mg=3.0",
            SYMBOLS_18, 4, 3.0, 0.25,
            lambda tv=tv: make_blended_fn([
                (0.50, top5_set, base.make_tsmom_fn(sym_data, SYMBOLS_TOP5, [7, 14, 21, 30], 20, tv, "4H", False, 0.0, 3.0)),
                (0.50, all18_set, base.make_keltner_envelope_fn(sym_data, SYMBOLS_18, 20, 1.5, "ema", "keltner", "4H", tv, 3.0, False)),
            ]),
        ))
        # Blend-3 with 1D TSMOM-Top5 (less churn) + 4H Keltner-18 + 4H Donchian20-18
        candidates.append((
            f"Blend-3 (1DTSMOM+4HKelt+4HDon) tv={tv:.2f}",
            SYMBOLS_18, 4, 3.0, 0.25,
            lambda tv=tv: make_blended_fn([
                (1.0 / 3.0, top5_set, base.make_tsmom_fn(sym_data, SYMBOLS_TOP5, [7, 14, 21, 30], 20, tv, "1D", False, 0.0, 3.0)),
                (1.0 / 3.0, all18_set, base.make_keltner_envelope_fn(sym_data, SYMBOLS_18, 20, 1.5, "ema", "keltner", "4H", tv, 3.0, False)),
                (1.0 / 3.0, all18_set, make_donchian_fn(sym_data, SYMBOLS_18, 20, 10, "4H", tv, 3.0, False)),
            ]),
        ))

    print("=== IN-SAMPLE RESULTS (ts < 2024-07-01 UTC) ===", flush=True)
    passing = []
    for name, syms, ev_h, max_lev, reb, fn_builder in candidates:
        res_is = run_sim_with_metrics(
            master_ts, sym_data, syms, fn_builder(),
            IS_START_TS, SPLIT_TS, eval_every_hours=ev_h,
            max_gross_leverage=max_lev, rebalance_threshold=reb,
        )
        ok = passes_is(res_is)
        tag = " [PASS]" if ok else ""
        print(fmt_res(name, res_is) + tag, flush=True)
        if ok:
            passing.append((name, syms, ev_h, max_lev, reb, fn_builder, res_is))

    print(f"\nIS Qualifying Portfolios: {len(passing)}/{len(candidates)}", flush=True)

    if not passing:
        print("\nNo portfolio met all IS criteria; OOS check skipped per strict rules.", flush=True)
        return

    end_ts = int(master_ts[-1]) + 1

    print("\n=== OUT-OF-SAMPLE CHECK (2024-07-01 -> 2026-12 UTC, ONE CHECK) ===", flush=True)
    for name, syms, ev_h, max_lev, reb, fn_builder, _ in passing:
        res_oos = run_sim_with_metrics(
            master_ts, sym_data, syms, fn_builder(),
            SPLIT_TS, end_ts, eval_every_hours=ev_h,
            max_gross_leverage=max_lev, rebalance_threshold=reb,
        )
        print(fmt_res(name, res_oos), flush=True)

    print("\n=== FULL 5Y CHECK (2021-12-20 -> 2026-12 UTC) + YEARLY PNL (2022..2026) ===", flush=True)
    for name, syms, ev_h, max_lev, reb, fn_builder, _ in passing:
        res_full = run_sim_with_metrics(
            master_ts, sym_data, syms, fn_builder(),
            IS_START_TS, end_ts, eval_every_hours=ev_h,
            max_gross_leverage=max_lev, rebalance_threshold=reb,
        )
        print(fmt_res(name, res_full), flush=True)
        yearly = compute_yearly_breakdown(res_full["sim_ts"], res_full["hourly_equity"])
        yr_str = " | ".join(
            f"{y['year']}: ${y['pnl_usd']:>+8.1f} ({y['ret_pct']:>+5.1f}%, DD={y['max_dd_pct']:.1f}%)"
            for y in yearly
        )
        print(f"   Yearly ($5k start): {yr_str}", flush=True)


if __name__ == "__main__":
    main()
