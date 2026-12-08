"""
Replay all real filled trades from 2026-11-30 to 2026-12-04 on actual Binance 1H candles
under 3 strategy versions:
  V1: Baseline (Strict BE after TP1 1.60R, no SoftBE, no Time-Stop)
  V2: Intermediate (SoftBE 0.60R + Tier A, no Time-Stop)
  V3: Current v2.9.8 (SoftBE 0.45R + Tier A + Time-Stop 24h)
"""

import datetime
import json
import urllib.request
from pathlib import Path

# Real filled trades from trading_state.db (Nov 30 - Dec 4, 2026)
# (label, symbol, side, entry, sl, fill_utc_iso, risk_usd_approx)
TRADES = [
    ("30/11 OPUSDT",   "OPUSDT",   "SHORT", 0.0695,  0.0733,  "2026-11-30T01:16:00+00:00", 125.0),
    ("30/11 AAVEUSDT", "AAVEUSDT", "SHORT", 92.17,   97.24,   "2026-11-30T01:16:00+00:00", 125.0),
    ("30/11 AVAXUSDT", "AVAXUSDT", "SHORT", 6.424,   6.777,   "2026-11-30T01:16:00+00:00", 125.0),
    ("03/12 ATOMUSDT", "ATOMUSDT", "SHORT", 1.118,   1.170,   "2026-12-03T15:11:00+00:00", 80.0),
    ("03/12 ETCUSDT",  "ETCUSDT",  "SHORT", 5.333,   5.557,   "2026-12-03T15:15:00+00:00", 80.0),
    ("04/12 XRPUSDT",  "XRPUSDT",  "SHORT", 0.8598,  0.9018,  "2026-12-04T04:18:00+00:00", 69.0),
    ("04/12 AVAXUSDT", "AVAXUSDT", "SHORT", 6.281,   6.600,   "2026-12-04T04:20:00+00:00", 69.0),
    ("04/12 ATOMUSDT", "ATOMUSDT", "SHORT", 1.111,   1.172,   "2026-12-04T03:06:00+00:00", 70.0),
    ("04/12 FILUSDT",  "FILUSDT",  "SHORT", 0.5008,  0.5283,  "2026-12-04T03:28:00+00:00", 70.0),
]


def fetch_1h(symbol: str, start_ms: int):
    url = f"https://fapi.binance.com/fapi/v1/klines?symbol={symbol}&interval=1h&startTime={start_ms}&limit=200"
    return json.loads(urllib.request.urlopen(url, timeout=10).read().decode())


def sim_trade(klines, side, entry, sl, soft_be_r, time_stop_h, tier_a):
    sl_dist = abs(entry - sl)
    tp1 = entry - sl_dist * 1.60 if side == "SHORT" else entry + sl_dist * 1.60
    tp2 = entry - sl_dist * 2.80 if side == "SHORT" else entry + sl_dist * 2.80
    tp3 = entry - sl_dist * 4.50 if side == "SHORT" else entry + sl_dist * 4.50

    cur_sl = sl
    be_active = False
    tp1_hit = False
    tp2_hit = False
    rem_w = 1.0
    realized_r = 0.0
    fee_r = (0.0004 * 2) / (sl_dist / entry)  # approx round-trip fee in R

    for age_h, k in enumerate(klines, 1):
        hi, lo, cl = float(k[2]), float(k[3]), float(k[4])

        # Check SL
        if (hi >= cur_sl) if side == "SHORT" else (lo <= cur_sl):
            pnl_r = ((entry - cur_sl) / sl_dist) if side == "SHORT" else ((cur_sl - entry) / sl_dist)
            realized_r += rem_w * pnl_r - fee_r * 0.5
            if tp2_hit:
                reason = "BE_TP2"
            elif tp1_hit:
                reason = "BE_TP1"
            elif be_active:
                reason = "TIER_A" if abs(cur_sl - entry) / entry > 0.005 else "SOFT_BE"
            else:
                reason = "FULL_SL"
            return realized_r, reason, age_h

        # TP1
        if not tp1_hit and ((lo <= tp1) if side == "SHORT" else (hi >= tp1)):
            realized_r += 0.35 * 1.60
            rem_w -= 0.35
            tp1_hit = True
            be_p = entry * (0.9985 if side == "SHORT" else 1.0015)
            if (side == "SHORT" and be_p < cur_sl) or (side == "LONG" and be_p > cur_sl):
                cur_sl = be_p
                be_active = True

        # TP2
        if tp1_hit and not tp2_hit and ((lo <= tp2) if side == "SHORT" else (hi >= tp2)):
            realized_r += 0.35 * 2.80
            rem_w -= 0.35
            tp2_hit = True

        # TP3
        if tp2_hit and rem_w > 0 and ((lo <= tp3) if side == "SHORT" else (hi >= tp3)):
            realized_r += rem_w * 4.50
            return realized_r, "TP3_FULL", age_h

        # SoftBE
        if soft_be_r is not None and not be_active and not tp1_hit:
            fav_r = ((entry - lo) / sl_dist) if side == "SHORT" else ((hi - entry) / sl_dist)
            if fav_r >= soft_be_r:
                be_p = entry * (0.9985 if side == "SHORT" else 1.0015)
                if (side == "SHORT" and be_p < cur_sl) or (side == "LONG" and be_p > cur_sl):
                    cur_sl = be_p
                    be_active = True

        # Tier A
        if tier_a and (tp1_hit or be_active):
            fav_pct = ((entry - lo) / entry * 100.0) if side == "SHORT" else ((hi - entry) / entry * 100.0)
            for thresh, lk in ((10.0, 6.0), (6.0, 3.2), (3.0, 2.2), (2.0, 1.4), (1.2, 0.8)):
                if fav_pct >= thresh:
                    t_sl = entry * (1.0 - lk / 100.0) if side == "SHORT" else entry * (1.0 + lk / 100.0)
                    if (side == "SHORT" and t_sl < cur_sl) or (side == "LONG" and t_sl > cur_sl):
                        cur_sl = t_sl
                    break

        # Time-Stop 24h
        if time_stop_h is not None and not tp1_hit and age_h >= time_stop_h:
            pnl_r = ((entry - cl) / sl_dist) if side == "SHORT" else ((cl - entry) / sl_dist)
            realized_r += rem_w * pnl_r - fee_r * 0.5
            return realized_r, "TIME_STOP", age_h

    # Still open at current price
    last_c = float(klines[-1][4])
    un_r = ((entry - last_c) / sl_dist) if side == "SHORT" else ((last_c - entry) / sl_dist)
    return realized_r + rem_w * un_r, "OPEN_NOW", len(klines)


def main():
    cache = {}
    tot = {"V1": 0.0, "V2": 0.0, "V3": 0.0}
    tot_usd = {"V1": 0.0, "V2": 0.0, "V3": 0.0}

    print(f"{'Lệnh':<16} | {'V1 (Strict BE)':<22} | {'V2 (SoftBE 0.60R)':<22} | {'V3 (v2.9.8 0.45R+TS)':<22}")
    print("-" * 92)
    for lbl, sym, side, entry, sl, fill_iso, risk_usd in TRADES:
        dt = datetime.datetime.fromisoformat(fill_iso)
        start_ms = int(dt.timestamp() * 1000)
        if (sym, start_ms) not in cache:
            cache[(sym, start_ms)] = fetch_1h(sym, start_ms)
        ks = cache[(sym, start_ms)]

        r1, res1, _ = sim_trade(ks, side, entry, sl, None, None, False)
        r2, res2, _ = sim_trade(ks, side, entry, sl, 0.60, None, True)
        r3, res3, _ = sim_trade(ks, side, entry, sl, 0.45, 24, True)

        tot["V1"] += r1; tot["V2"] += r2; tot["V3"] += r3
        tot_usd["V1"] += r1 * risk_usd; tot_usd["V2"] += r2 * risk_usd; tot_usd["V3"] += r3 * risk_usd

        print(
            f"{lbl:<16} | {r1:>+5.2f}R ({res1:<9}) | {r2:>+5.2f}R ({res2:<9}) | {r3:>+5.2f}R ({res3:<9})"
        )

    print("-" * 92)
    print(
        f"{'TỔNG (9 lệnh)':<16} | {tot['V1']:>+5.2f}R (${tot_usd['V1']:>+7.1f}) | "
        f"{tot['V2']:>+5.2f}R (${tot_usd['V2']:>+7.1f}) | {tot['V3']:>+5.2f}R (${tot_usd['V3']:>+7.1f})"
    )


if __name__ == "__main__":
    main()
