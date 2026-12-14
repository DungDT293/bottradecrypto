"""
Walk-forward empirical backtest comparing Quantum AI TP1 & Soft-Breakeven variants
on 120 days of real Binance Futures 1H/4H historical klines.
"""

import json
import math
import time
import urllib.request
from pathlib import Path
import sys

REPO_ROOT = Path(r"d:\TOOL DUNG CODE\bottradecrypto")
sys.path.insert(0, str(REPO_ROOT))

from config.config import load_config
from services.quantum_ai_engine import (
    QuantumAIEngine,
    apply_cross_sectional_breadth,
    apply_cross_sectional_rs_ranks,
    calculate_atr,
    calculate_bollinger_bands,
    calculate_ema,
    calculate_rsi,
    calculate_rsi_series,
    calculate_stoch_rsi,
    compute_1d_bundle,
    compute_2h_bundle,
    compute_4h_bundle,
    detect_divergence,
    detect_liquidity_sweep,
    detect_order_block,
)

SYMBOLS = [
    "BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT",
    "ADAUSDT", "DOGEUSDT", "AVAXUSDT", "LINKUSDT", "AAVEUSDT",
    "OPUSDT", "SUIUSDT", "ARBUSDT", "NEARUSDT", "APTUSDT",
]

DAYS = 120


def fetch_klines(symbol: str, interval: str, days: int):
    now_ms = int(time.time() * 1000)
    start_ms = now_ms - days * 86400 * 1000
    all_k = []
    cur = start_ms
    while cur < now_ms:
        url = f"https://fapi.binance.com/fapi/v1/klines?symbol={symbol}&interval={interval}&startTime={cur}&limit=1000"
        with urllib.request.urlopen(url, timeout=15) as r:
            batch = json.loads(r.read().decode())
        if not batch:
            break
        all_k.extend(batch)
        last_open = int(batch[-1][0])
        if last_open <= cur or len(batch) < 1000:
            break
        cur = last_open + 1
    # Keep only closed candles
    return [k for k in all_k if int(k[6]) < now_ms]


def build_snapshot(sym, k1h, k4h, k2h, k1d, btc_trend_4h=None):
    if len(k1h) < 60 or len(k4h) < 60:
        return None
    opens = [float(k[1]) for k in k1h]
    highs = [float(k[2]) for k in k1h]
    lows = [float(k[3]) for k in k1h]
    closes = [float(k[4]) for k in k1h]
    vols = [float(k[5]) for k in k1h]
    p = closes[-1]
    last_o, last_h, last_l, last_c = opens[-1], highs[-1], lows[-1], closes[-1]
    rng = max(1e-9, last_h - last_l)
    uw_r = (last_h - max(last_o, last_c)) / rng
    lw_r = (min(last_o, last_c) - last_l) / rng

    ema20 = calculate_ema(closes, 20)
    ema50 = calculate_ema(closes, 50)
    rsi = calculate_rsi(closes, 14)
    rsi_series = calculate_rsi_series(closes, 14)
    atr = calculate_atr(highs, lows, closes, 14)
    k_s, d_s = calculate_stoch_rsi(closes)
    mid_bb, upper_bb, lower_bb, pct_b = calculate_bollinger_bands(closes)
    div = detect_divergence(closes, rsi_series)
    sweep = detect_liquidity_sweep(highs, lows, closes, opens)
    ob = detect_order_block(opens, highs, lows, closes)

    b4 = compute_4h_bundle(k4h, closes, highs, lows)
    b2 = compute_2h_bundle(k2h) if len(k2h) >= 25 else {}
    b1 = compute_1d_bundle(k1d) if len(k1d) >= 25 else {}

    vol_ma20 = sum(vols[-21:-1]) / 20 if len(vols) >= 21 else vols[-1]
    vol_r = vols[-1] / vol_ma20 if vol_ma20 > 0 else 1.0
    chg24 = ((p - closes[-24]) / closes[-24]) * 100 if len(closes) >= 24 else 0.0

    tick = 0.0001 if p < 2 else (0.001 if p < 20 else 0.01)
    out = {
        "symbol": sym,
        "current_price": p,
        "open": last_o,
        "ema20": ema20,
        "ema50": ema50,
        "ema_4h_20": b4["ema_4h_20"],
        "ema_4h_50": b4["ema_4h_50"],
        "atr_4h": b4["atr_4h"],
        "adx_4h": b4["adx_4h"],
        "er_4h": b4["er_4h"],
        "chop_4h": b4.get("chop_4h"),
        "trend_4h": b4["trend_4h"],
        "ret_7d_vol_adj": b4["ret_7d_vol_adj"],
        "ret_14d_vol_adj": b4["ret_14d_vol_adj"],
        "donchian_high_20": b4.get("donchian_high_20", 0.0),
        "donchian_low_20": b4.get("donchian_low_20", 0.0),
        "last_4h_close": b4.get("last_4h_close", 0.0),
        "prev_4h_close": b4.get("prev_4h_close", 0.0),
        "last_4h_close_ms": b4.get("last_4h_close_ms", 0),
        **b2,
        **b1,
        "rsi": rsi,
        "rsi_14": rsi,
        "rsi_series": rsi_series,
        "atr": atr,
        "atr_14": atr,
        "k_stoch": k_s,
        "d_stoch": d_s,
        "mid_bb": mid_bb,
        "upper_bb": upper_bb,
        "lower_bb": lower_bb,
        "pct_b": pct_b,
        "divergence": div,
        "sweep": sweep,
        "order_block": ob,
        "vol_ratio": vol_r,
        "upper_wick_ratio": uw_r,
        "lower_wick_ratio": lw_r,
        "change_24h": chg24,
        "recent_high": max(highs[-25:-1]) if len(highs) >= 25 else max(highs[:-1]),
        "recent_low": min(lows[-25:-1]) if len(lows) >= 25 else min(lows[:-1]),
        "last_high": last_h,
        "last_low": last_l,
        "tick_size": tick,
    }
    if btc_trend_4h is not None:
        out["btc_trend_4h"] = btc_trend_4h
    return out


def simulate_variant(setups_by_bar, data_1h, timestamps, tp1_r: float, soft_be_r: float | None, label: str):
    equity = 5000.0
    peak_eq = equity
    max_dd = 0.0
    risk_pct = 0.025
    fee_rate = 0.0004  # 0.04% per side
    max_slots = 3

    open_pos = []  # dicts
    closed = []

    for idx, ts in enumerate(timestamps):
        # 1. Update open positions on bar [idx]
        still_open = []
        for pos in open_pos:
            sym = pos["symbol"]
            bar = data_1h[sym].get(ts)
            if bar is None:
                still_open.append(pos)
                continue
            hi, lo, cl = float(bar[2]), float(bar[3]), float(bar[4])
            side = pos["side"]
            entry = pos["entry"]
            sl = pos["sl"]
            sl_dist = pos["sl_dist"]

            # Check SL first (conservative intrabar ordering)
            sl_hit = (lo <= sl) if side == "LONG" else (hi >= sl)
            if sl_hit:
                exit_p = sl
                pnl_r = ((exit_p - entry) / sl_dist) if side == "LONG" else ((entry - exit_p) / sl_dist)
                gross = pos["rem_weight"] * pos["risk_usd"] * pnl_r
                fees = pos["notional_usd"] * pos["rem_weight"] * fee_rate
                pos["realized_usd"] += (gross - fees)
                equity += (gross - fees)
                pos["exit_reason"] = "BE" if pos["be_active"] else "SL"
                closed.append(pos)
                continue

            # Check TP1 / TP2 / TP3
            if not pos["tp1_hit"]:
                tp1 = pos["tp1"]
                hit1 = (hi >= tp1) if side == "LONG" else (lo <= tp1)
                if hit1:
                    w = 0.35
                    gross = w * pos["risk_usd"] * pos["tp1_r"]
                    fees = pos["notional_usd"] * w * fee_rate
                    pos["realized_usd"] += (gross - fees)
                    equity += (gross - fees)
                    pos["rem_weight"] -= w
                    pos["tp1_hit"] = True
                    # Lock BE after TP1
                    be_p = entry * (1.0015 if side == "LONG" else 0.9985)
                    if (side == "LONG" and be_p > pos["sl"]) or (side == "SHORT" and be_p < pos["sl"]):
                        pos["sl"] = be_p
                        pos["be_active"] = True

            if pos["tp1_hit"] and not pos["tp2_hit"]:
                tp2 = pos["tp2"]
                hit2 = (hi >= tp2) if side == "LONG" else (lo <= tp2)
                if hit2:
                    w = 0.35
                    gross = w * pos["risk_usd"] * pos["tp2_r"]
                    fees = pos["notional_usd"] * w * fee_rate
                    pos["realized_usd"] += (gross - fees)
                    equity += (gross - fees)
                    pos["rem_weight"] -= w
                    pos["tp2_hit"] = True

            if pos["tp2_hit"] and pos["rem_weight"] > 0:
                tp3 = pos["tp3"]
                hit3 = (hi >= tp3) if side == "LONG" else (lo <= tp3)
                if hit3:
                    w = pos["rem_weight"]
                    gross = w * pos["risk_usd"] * pos["tp3_r"]
                    fees = pos["notional_usd"] * w * fee_rate
                    pos["realized_usd"] += (gross - fees)
                    equity += (gross - fees)
                    pos["rem_weight"] = 0.0
                    pos["exit_reason"] = "TP3"
                    closed.append(pos)
                    continue

            # Pre-TP1 Soft Breakeven check (only if not already BE and reached soft_be_r)
            if soft_be_r is not None and not pos["be_active"] and not pos["tp1_hit"]:
                fav_r = ((hi - entry) / sl_dist) if side == "LONG" else ((entry - lo) / sl_dist)
                if fav_r >= soft_be_r:
                    be_p = entry * (1.0015 if side == "LONG" else 0.9985)
                    if (side == "LONG" and be_p > pos["sl"]) or (side == "SHORT" and be_p < pos["sl"]):
                        pos["sl"] = be_p
                        pos["be_active"] = True

            still_open.append(pos)
        open_pos = still_open

        # Track DD
        if equity > peak_eq:
            peak_eq = equity
        dd = (peak_eq - equity) / peak_eq * 100.0
        if dd > max_dd:
            max_dd = dd

        # 2. Enter new setups if slot available
        if len(open_pos) < max_slots and ts in setups_by_bar:
            open_syms = {p["symbol"] for p in open_pos}
            for s in setups_by_bar[ts]:
                if len(open_pos) >= max_slots:
                    break
                if s["symbol"] in open_syms:
                    continue
                entry = s["entry_price"]
                sl = s["stop_loss"]
                sl_dist = abs(entry - sl)
                if sl_dist <= 0:
                    continue
                side = s["direction"]
                risk_usd = equity * risk_pct
                notional_usd = risk_usd / (sl_dist / entry)
                entry_fee = notional_usd * fee_rate
                equity -= entry_fee

                tp2_r, tp3_r = 2.80, 4.50
                tp1 = entry + sl_dist * tp1_r if side == "LONG" else entry - sl_dist * tp1_r
                tp2 = entry + sl_dist * tp2_r if side == "LONG" else entry - sl_dist * tp2_r
                tp3 = entry + sl_dist * tp3_r if side == "LONG" else entry - sl_dist * tp3_r

                open_pos.append({
                    "symbol": s["symbol"],
                    "side": side,
                    "entry": entry,
                    "sl": sl,
                    "sl_dist": sl_dist,
                    "tp1": tp1,
                    "tp2": tp2,
                    "tp3": tp3,
                    "tp1_r": tp1_r,
                    "tp2_r": tp2_r,
                    "tp3_r": tp3_r,
                    "risk_usd": risk_usd,
                    "notional_usd": notional_usd,
                    "rem_weight": 1.0,
                    "tp1_hit": False,
                    "tp2_hit": False,
                    "be_active": False,
                    "realized_usd": -entry_fee,
                    "exit_reason": None,
                })
                open_syms.add(s["symbol"])

    # Stats on closed trades
    wins = [t for t in closed if t["realized_usd"] > 0]
    losses = [t for t in closed if t["realized_usd"] < 0]
    tp1_hits = sum(1 for t in closed if t["tp1_hit"])
    be_exits = sum(1 for t in closed if t["exit_reason"] == "BE")
    sl_exits = sum(1 for t in closed if t["exit_reason"] == "SL")
    gross_win = sum(t["realized_usd"] for t in wins)
    gross_loss = abs(sum(t["realized_usd"] for t in losses))
    pf = gross_win / gross_loss if gross_loss > 0 else 99.9
    net_ret = (equity - 5000.0) / 5000.0 * 100.0
    wr = len(wins) / len(closed) * 100.0 if closed else 0.0
    print(f"{label:<28} | Trades={len(closed):>3} | WinRate={wr:>5.1f}% | TP1_Hit={tp1_hits:>3} ({(tp1_hits/max(1,len(closed))*100):>4.1f}%) | BE_Exit={be_exits:>2} | FullSL={sl_exits:>2} | PF={pf:>4.2f} | Net={net_ret:>+6.2f}% (${equity-5000:>+7.1f}) | MaxDD={max_dd:>5.2f}%")


def main():
    print(f"Downloading {DAYS}d Binance Futures 1H/4H/2H/1D klines for {len(SYMBOLS)} symbols...")
    data_1h, data_4h, data_2h, data_1d = {}, {}, {}, {}
    for sym in SYMBOLS:
        k1h = fetch_klines(sym, "1h", DAYS + 15)
        k4h = fetch_klines(sym, "4h", DAYS + 30)
        k2h = fetch_klines(sym, "2h", DAYS + 15)
        k1d = fetch_klines(sym, "1d", DAYS + 45)
        data_1h[sym] = {int(k[0]): k for k in k1h}
        data_4h[sym] = k4h
        data_2h[sym] = k2h
        data_1d[sym] = k1d

    btc_ts = sorted(data_1h["BTCUSDT"].keys())
    # Warmup first 200 hourly bars
    sim_ts = btc_ts[200:]
    cfg = load_config(str(REPO_ROOT / "config.yaml"))
    engine = QuantumAIEngine(cfg, None)

    print(f"Scanning {len(sim_ts)} hourly bars across {len(SYMBOLS)} pairs with QuantumAIEngine...")
    setups_by_bar = {}
    # Pre-index sorted lists for fast slicing
    list_1h = {sym: sorted(data_1h[sym].items()) for sym in SYMBOLS}
    total_raw_signals = 0

    for ts in sim_ts:
        snapshots = []
        btc_trend_4h = None
        # Build BTC first
        for sym in SYMBOLS:
            k1h_slice = [k for t, k in list_1h[sym] if t <= ts][-160:]
            k4h_slice = [k for k in data_4h[sym] if int(k[6]) <= ts][-120:]
            k2h_slice = [k for k in data_2h[sym] if int(k[6]) <= ts][-80:]
            k1d_slice = [k for k in data_1d[sym] if int(k[6]) <= ts][-60:]
            m = build_snapshot(sym, k1h_slice, k4h_slice, k2h_slice, k1d_slice, btc_trend_4h)
            if m:
                if sym == "BTCUSDT":
                    btc_trend_4h = m.get("trend_4h")
                snapshots.append(m)

        if len(snapshots) < 8:
            continue
        apply_cross_sectional_breadth(snapshots)
        apply_cross_sectional_rs_ranks(snapshots)

        bar_setups = []
        for m in snapshots:
            s = engine.evaluate_hybrid_limit_pullback(m)
            if not s:
                s = engine.evaluate_quantum_85pct_confluence(m)
            if not s:
                s = engine.evaluate_admin_archetypes(m)
            if s and s.get("has_setup"):
                bar_setups.append(s)
        if bar_setups:
            bar_setups.sort(key=lambda x: x.get("confidence", 0), reverse=True)
            setups_by_bar[ts] = bar_setups
            total_raw_signals += len(bar_setups)

    print(f"Total causal setups detected: {total_raw_signals} across {len(setups_by_bar)} bars.\n")
    print("=" * 125)
    simulate_variant(setups_by_bar, data_1h, sim_ts, tp1_r=1.60, soft_be_r=None, label="Baseline (TP1=1.6R, Strict)")
    simulate_variant(setups_by_bar, data_1h, sim_ts, tp1_r=1.20, soft_be_r=None, label="TP1=1.2R (Strict BE)")
    simulate_variant(setups_by_bar, data_1h, sim_ts, tp1_r=1.00, soft_be_r=None, label="TP1=1.0R (Strict BE)")
    simulate_variant(setups_by_bar, data_1h, sim_ts, tp1_r=1.60, soft_be_r=0.60, label="TP1=1.6R + SoftBE @ 0.6R")
    simulate_variant(setups_by_bar, data_1h, sim_ts, tp1_r=1.20, soft_be_r=0.60, label="TP1=1.2R + SoftBE @ 0.6R")
    print("=" * 125)


if __name__ == "__main__":
    main()
