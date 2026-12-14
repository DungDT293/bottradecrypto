import asyncio
import json
import logging
import math
import os
import time
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Dict, List, Optional, Tuple
import aiohttp
import numpy as np

from config.config import AppConfig

logger = logging.getLogger("quantum_ai_engine")


def calculate_ema(prices: List[float], period: int) -> float:
    if not prices:
        return 0.0
    if len(prices) < period:
        return prices[-1]
    k = 2.0 / (period + 1)
    ema = sum(prices[:period]) / period
    for p in prices[period:]:
        ema = p * k + ema * (1.0 - k)
    return ema


def calculate_rsi(prices: List[float], period: int = 14) -> float:
    if len(prices) < period + 1:
        return 50.0
    deltas = [prices[i+1] - prices[i] for i in range(len(prices)-1)]
    gains = [d if d > 0 else 0.0 for d in deltas]
    losses = [-d if d < 0 else 0.0 for d in deltas]
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    for i in range(period, len(deltas)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period
    if avg_loss <= 1e-9:
        return 100.0
    rs = avg_gain / avg_loss
    return 100.0 - (100.0 / (1.0 + rs))


def calculate_rsi_series(closes: List[float], period: int = 14) -> List[float]:
    """Calculates full rolling RSI array for momentum divergence detection."""
    n = len(closes)
    if n < period + 1:
        return [50.0] * n
    
    rsi_list = [50.0] * period
    deltas = [closes[i+1] - closes[i] for i in range(n - 1)]
    gains = [d if d > 0 else 0.0 for d in deltas]
    losses = [-d if d < 0 else 0.0 for d in deltas]
    
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    
    if avg_loss <= 1e-9:
        rsi_list.append(100.0)
    else:
        rs = avg_gain / avg_loss
        rsi_list.append(100.0 - (100.0 / (1.0 + rs)))
        
    for i in range(period, len(deltas)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period
        if avg_loss <= 1e-9:
            rsi_list.append(100.0)
        else:
            rs = avg_gain / avg_loss
            rsi_list.append(100.0 - (100.0 / (1.0 + rs)))
            
    return rsi_list


def calculate_atr(highs: List[float], lows: List[float], closes: List[float], period: int = 14) -> float:
    if len(closes) < period + 1:
        return (highs[-1] - lows[-1]) if highs and lows else 0.0
    tr_list = []
    for i in range(1, len(closes)):
        h = highs[i]
        l = lows[i]
        prev_c = closes[i-1]
        tr = max(h - l, abs(h - prev_c), abs(l - prev_c))
        tr_list.append(tr)
    return sum(tr_list[-period:]) / period


def calculate_adx(highs: List[float], lows: List[float], closes: List[float], period: int = 14) -> float:
    """Calculates Wilder-smoothed ADX(14) trend strength indicator."""
    n = len(closes)
    if n < period * 2 + 1 or len(highs) != n or len(lows) != n:
        return 20.0
    tr_l, pdm_l, mdm_l = [], [], []
    for i in range(1, n):
        tr = max(highs[i] - lows[i], abs(highs[i] - closes[i - 1]), abs(lows[i] - closes[i - 1]))
        up = highs[i] - highs[i - 1]
        dn = lows[i - 1] - lows[i]
        tr_l.append(tr)
        pdm_l.append(up if (up > dn and up > 0.0) else 0.0)
        mdm_l.append(dn if (dn > up and dn > 0.0) else 0.0)
    atr_sm = sum(tr_l[:period]) / period
    pdm_sm = sum(pdm_l[:period]) / period
    mdm_sm = sum(mdm_l[:period]) / period
    dx_vals = []
    for i in range(period, len(tr_l)):
        atr_sm = (atr_sm * (period - 1) + tr_l[i]) / period
        pdm_sm = (pdm_sm * (period - 1) + pdm_l[i]) / period
        mdm_sm = (mdm_sm * (period - 1) + mdm_l[i]) / period
        if atr_sm > 1e-12:
            pdi = 100.0 * pdm_sm / atr_sm
            mdi = 100.0 * mdm_sm / atr_sm
            denom = pdi + mdi
            dx = 100.0 * abs(pdi - mdi) / denom if denom > 1e-12 else 0.0
        else:
            dx = 0.0
        dx_vals.append(dx)
    if len(dx_vals) < period:
        return 20.0
    adx_val = sum(dx_vals[:period]) / period
    for dx in dx_vals[period:]:
        adx_val = (adx_val * (period - 1) + dx) / period
    return float(adx_val)


def calculate_efficiency_ratio(closes: List[float], window: int = 20) -> float:
    """Calculates Kaufman Efficiency Ratio (0..1) measuring directional persistence vs chop."""
    if len(closes) <= window:
        return 0.3
    net = abs(closes[-1] - closes[-1 - window])
    tot = sum(abs(closes[i] - closes[i - 1]) for i in range(len(closes) - window, len(closes)))
    return float(net / tot) if tot > 1e-12 else 0.0


_FUNDING_HIST_CACHE: Dict[str, Tuple[float, List[float]]] = {}
_OI_HIST_CACHE: Dict[str, Tuple[float, Optional[float]]] = {}


def calculate_choppiness_index(
    highs: List[float],
    lows: List[float],
    closes: List[float],
    period: int = 14,
) -> float:
    """Computes Dreiss Choppiness Index (0-100): <38.2 trending, >55 choppy sideways."""
    n = min(len(highs), len(lows), len(closes))
    if n < period + 1 or period <= 1:
        return 50.0
    atr_sum = 0.0
    for i in range(n - period, n):
        tr = max(
            highs[i] - lows[i],
            abs(highs[i] - closes[i - 1]),
            abs(lows[i] - closes[i - 1]),
        )
        atr_sum += tr
    hl_range = max(highs[n - period : n]) - min(lows[n - period : n])
    if hl_range <= 1e-12 or atr_sum <= 1e-12:
        return 61.8
    ratio = atr_sum / hl_range
    if ratio <= 1.0:
        return 0.0
    raw = 100.0 * math.log10(ratio) / math.log10(float(period))
    return round(min(100.0, max(0.0, raw)), 2)


def compute_taker_flow_metrics(
    closed_klines: Optional[List[Any]],
    z_window: int = 20,
) -> Tuple[Optional[float], Optional[float]]:
    """
    Computes closed-bar Taker Buy Ratio (k[9] / k[5]) and causal z-score vs prior bars.
    Returns (None, None) when taker buy volume column [9] is unavailable (e.g. synthetic fixtures).
    """
    if not closed_klines or len(closed_klines) < 5:
        return None, None
    ratios: List[float] = []
    positive_taker_bars = 0
    for k in closed_klines:
        if not isinstance(k, (list, tuple)) or len(k) < 10:
            continue
        vol = float(k[5] or 0.0)
        taker_buy = float(k[9] or 0.0)
        if vol > 0.0:
            if taker_buy > 0.0:
                positive_taker_bars += 1
            ratios.append(min(1.0, max(0.0, taker_buy / vol)))
    if len(ratios) < 5 or positive_taker_bars == 0:
        return None, None
    latest_ratio = round(ratios[-1], 4)
    hist = ratios[max(0, len(ratios) - z_window - 1) : -1]
    if len(hist) < 4:
        return latest_ratio, None
    mu = sum(hist) / len(hist)
    sd = max(0.01, float(np.std(hist)))
    z_score = round((ratios[-1] - mu) / sd, 3)
    return latest_ratio, z_score


def apply_soft_oi_telemetry(
    setup: Dict[str, Any],
    oi_24h_pct: Optional[float],
    enabled: bool = True,
) -> Dict[str, Any]:
    """Applies non-blocking 24H Open Interest velocity confidence/rationale telemetry."""
    if not enabled or oi_24h_pct is None or not isinstance(setup, dict) or not setup.get("has_setup"):
        return setup
    if "oi_24h_pct" in setup:
        return setup
    oi_val = round(float(oi_24h_pct), 2)
    setup["oi_24h_pct"] = oi_val
    delta = 2 if oi_val > 0.0 else -1
    base_conf = int(setup.get("confidence", 86) or 86)
    setup["confidence"] = max(84, min(96, base_conf + delta))
    tag = "Dòng tiền mở mới" if oi_val > 0.0 else "Deleveraging"
    rationale = str(setup.get("rationale", "") or "")
    setup["rationale"] = f"{rationale} [OI24h={oi_val:+.1f}% {tag}]".strip()
    return setup


async def fetch_oi_24h_change_pct(client: Any, symbol: str) -> Optional[float]:
    """
    Fetches 24H Open Interest velocity (% change over 6 closed 4H intervals) from Binance
    /futures/data/openInterestHist (IP Weight 0, 30-day history, cached 30m).
    Returns None gracefully on offline/demo/error or outside mocked test runs.
    """
    if os.getenv("PYTEST_CURRENT_TEST") and not getattr(client, "_test_allow_oi", False):
        return None
    sym = str(symbol or "").upper().strip()
    if not sym or client is None or not hasattr(client, "_get_session"):
        return None

    now = time.time()
    cached = _OI_HIST_CACHE.get(sym)
    if cached and (now - cached[0]) < 1800.0:
        return cached[1]

    base_url = str(getattr(client, "base_url", "") or "").rstrip("/")
    candidate_urls: List[str] = []
    if base_url and "demo-fapi" not in base_url and "testnet" not in base_url:
        candidate_urls.append(f"{base_url}/futures/data/openInterestHist?symbol={sym}&period=4h&limit=8")
    mainnet_url = f"https://fapi.binance.com/futures/data/openInterestHist?symbol={sym}&period=4h&limit=8"
    if mainnet_url not in candidate_urls:
        candidate_urls.append(mainnet_url)

    oi_pct: Optional[float] = None
    try:
        session = await client._get_session()
        if session is None:
            return None
        for url in candidate_urls:
            try:
                async with session.get(url, timeout=aiohttp.ClientTimeout(total=4.5)) as resp:
                    if resp.status != 200:
                        continue
                    data = await resp.json()
                    if isinstance(data, list) and len(data) >= 2:
                        ordered = sorted(data, key=lambda x: int(x.get("timestamp", 0) or 0))
                        idx_prev = max(0, len(ordered) - 7)
                        curr_raw = ordered[-1].get("sumOpenInterestValue") or ordered[-1].get("sumOpenInterest")
                        prev_raw = ordered[idx_prev].get("sumOpenInterestValue") or ordered[idx_prev].get("sumOpenInterest")
                        curr_v = float(curr_raw or 0.0)
                        prev_v = float(prev_raw or 0.0)
                        if prev_v > 0.0 and curr_v > 0.0:
                            oi_pct = round(((curr_v - prev_v) / prev_v) * 100.0, 2)
                            break
            except Exception:
                continue
    except Exception:
        oi_pct = None

    _OI_HIST_CACHE[sym] = (now, oi_pct)
    return oi_pct


def filter_closed_klines(klines: Optional[List[Any]], fallback_drop_min: int = 50) -> List[Any]:
    """Drops the unclosed forming candle strictly using Binance close_time_ms (k[6])."""
    if not klines:
        return []
    now_ms = int(time.time() * 1000)
    # Use exchange close_time (k[6]) whenever valid epoch ms are present
    valid_close_times = [k for k in klines if len(k) >= 7 and int(k[6] or 0) > 1_000_000_000_000]
    if len(valid_close_times) == len(klines):
        closed = [k for k in klines if int(k[6]) <= now_ms]
        return closed if closed else klines[:-1]
    return klines[:-1] if len(klines) >= fallback_drop_min else list(klines)


def compute_btc_vol_target_multiplier(
    btc_klines_4h: Optional[List[Any]],
    min_mult: float = 0.65,
    max_mult: float = 1.25,
) -> float:
    """Computes causal BTC 4H volatility-targeting multiplier in [min_mult, max_mult]."""
    closed = filter_closed_klines(btc_klines_4h, fallback_drop_min=80)
    if len(closed) < 60:
        return 1.0
    closes = [float(k[4]) for k in closed if float(k[4]) > 0]
    if len(closes) < 60:
        return 1.0
    rets = [(closes[i] / closes[i - 1]) - 1.0 for i in range(1, len(closes))]
    if len(rets) < 42:
        return 1.0
    curr_vol = float(np.std(rets[-42:]))
    if curr_vol <= 1e-9:
        return 1.0
    window = 42
    rolling_vols = [
        float(np.std(rets[i - window : i]))
        for i in range(window, len(rets) + 1)
    ]
    target_vol = float(np.median(rolling_vols)) if rolling_vols else curr_vol
    raw_mult = target_vol / max(curr_vol, 1e-6)
    return round(float(max(min_mult, min(max_mult, raw_mult))), 4)


def compute_2h_bundle(klines_2h: Optional[List[Any]]) -> Dict[str, Any]:
    """Computes causal 2H EMA20/50, RSI14, ATR14, and latest closed bar capitulation metrics."""
    closed = filter_closed_klines(klines_2h, fallback_drop_min=55)
    if len(closed) < 25:
        return {}
    o2 = [float(k[1]) for k in closed]
    h2 = [float(k[2]) for k in closed]
    l2 = [float(k[3]) for k in closed]
    c2 = [float(k[4]) for k in closed]
    ema_2h_20 = calculate_ema(c2, min(len(c2), 20))
    ema_2h_50 = calculate_ema(c2, min(len(c2), 50))
    rsi_2h = calculate_rsi(c2, 14)
    atr_2h = calculate_atr(h2, l2, c2, 14)
    last_o, last_h, last_l, last_c = o2[-1], h2[-1], l2[-1], c2[-1]
    rng = max(1e-9, last_h - last_l)
    lw_ratio = max(0.0, (min(last_o, last_c) - last_l) / rng)
    uw_ratio = max(0.0, (last_h - max(last_o, last_c)) / rng)
    drop_atr = max(0.0, (last_o - last_c) / atr_2h) if atr_2h > 1e-9 else 0.0
    spike_atr = max(0.0, (last_c - last_o) / atr_2h) if atr_2h > 1e-9 else 0.0
    taker_buy_ratio_2h, taker_flow_z_2h = compute_taker_flow_metrics(closed)
    return {
        "ema_2h_20": ema_2h_20,
        "ema_2h_50": ema_2h_50,
        "rsi_2h": rsi_2h,
        "atr_2h": atr_2h,
        "bar2h_open": last_o,
        "bar2h_close": last_c,
        "bar2h_high": last_h,
        "bar2h_low": last_l,
        "lower_wick_2h_ratio": lw_ratio,
        "upper_wick_2h_ratio": uw_ratio,
        "knife_2h_drop_atr": drop_atr,
        "knife_2h_spike_atr": spike_atr,
        "taker_buy_ratio_2h": taker_buy_ratio_2h,
        "taker_flow_z_2h": taker_flow_z_2h,
    }


def compute_1d_bundle(klines_1d: Optional[List[Any]]) -> Dict[str, Any]:
    """Computes causal 1D EMA50/EMA200, ADX14, and Efficiency Ratio for Soft Gate & Donchian 1D Filter."""
    closed = filter_closed_klines(klines_1d, fallback_drop_min=60)
    if len(closed) < 35:
        return {}
    h1d = [float(k[2]) for k in closed]
    l1d = [float(k[3]) for k in closed]
    c1d = [float(k[4]) for k in closed]
    ema_1d_50 = calculate_ema(c1d, min(len(c1d), 50))
    ema_1d_200 = calculate_ema(c1d, min(len(c1d), 200))
    adx_1d = calculate_adx(h1d, l1d, c1d, 14)
    er_1d = calculate_efficiency_ratio(c1d, min(20, len(c1d) - 1))
    close_1d = c1d[-1]
    if close_1d > ema_1d_50 and ema_1d_50 >= ema_1d_200:
        trend_1d = "BULLISH"
    elif close_1d < ema_1d_50 and ema_1d_50 <= ema_1d_200:
        trend_1d = "BEARISH"
    else:
        trend_1d = "CHOPPY"
    return {
        "close_1d": close_1d,
        "ema_1d_50": ema_1d_50,
        "ema_1d_200": ema_1d_200,
        "adx_1d": adx_1d,
        "er_1d": er_1d,
        "trend_1d": trend_1d,
    }


def compute_4h_bundle(
    klines_4h: Optional[List[Any]],
    fallback_closes: List[float],
    fallback_highs: Optional[List[float]] = None,
    fallback_lows: Optional[List[float]] = None,
) -> Dict[str, Any]:
    """
    Computes genuine 4H trend, ATR(14), ADX(14), Efficiency Ratio, Donchian20 levels,
    and volatility-normalized 7d/14d returns for cross-sectional ranking.
    Falls back cleanly to 1H series if 4H bars are unavailable.
    """
    donchian_high_20 = 0.0
    donchian_low_20 = 0.0
    last_4h_close = 0.0
    prev_4h_close = 0.0
    last_4h_close_ms = 0
    if klines_4h and len(klines_4h) >= 35:
        series_4h = filter_closed_klines(klines_4h, fallback_drop_min=55)
        c4 = [float(k[4]) for k in series_4h]
        h4 = [float(k[2]) for k in series_4h]
        l4 = [float(k[3]) for k in series_4h]
        ema_4h_20 = calculate_ema(c4, min(len(c4), 20))
        ema_4h_50 = calculate_ema(c4, min(len(c4), 50))
        atr_4h = calculate_atr(h4, l4, c4, 14)
        adx_4h = calculate_adx(h4, l4, c4, 14)
        er_4h = calculate_efficiency_ratio(c4, min(20, len(c4) - 1))
        chop_4h = calculate_choppiness_index(h4, l4, c4, 14)
        close_ref = c4[-1]
        last_4h_close = c4[-1]
        if len(c4) >= 2:
            prev_4h_close = c4[-2]
        if series_4h and len(series_4h[-1]) >= 7:
            last_4h_close_ms = int(series_4h[-1][6] or 0)
        if len(h4) >= 21 and len(l4) >= 21:
            donchian_high_20 = max(h4[-21:-1])
            donchian_low_20 = min(l4[-21:-1])

        ret_7d = None
        if len(c4) >= 43 and c4[-43] > 0:
            r7 = (c4[-1] / c4[-43]) - 1.0
            pcts = [(c4[i] / c4[i - 1] - 1.0) for i in range(len(c4) - 42, len(c4)) if c4[i - 1] > 0]
            vol7 = float(np.std(pcts)) * (len(pcts) ** 0.5) if pcts else 0.02
            ret_7d = r7 / max(vol7, 0.02)

        ret_14d = None
        if len(c4) >= 85 and c4[-85] > 0:
            r14 = (c4[-1] / c4[-85]) - 1.0
            pcts14 = [(c4[i] / c4[i - 1] - 1.0) for i in range(len(c4) - 84, len(c4)) if c4[i - 1] > 0]
            vol14 = float(np.std(pcts14)) * (len(pcts14) ** 0.5) if pcts14 else 0.03
            ret_14d = r14 / max(vol14, 0.03)
        elif ret_7d is not None:
            ret_14d = ret_7d
    else:
        ema_4h_20 = calculate_ema(fallback_closes, min(len(fallback_closes), 80))
        ema_4h_50 = calculate_ema(fallback_closes, min(len(fallback_closes), 120))
        atr_1h = calculate_atr(fallback_highs or fallback_closes, fallback_lows or fallback_closes, fallback_closes, 14)
        atr_4h = atr_1h * 1.6 if atr_1h > 0 else 0.0
        adx_4h = calculate_adx(fallback_highs or fallback_closes, fallback_lows or fallback_closes, fallback_closes, 14)
        er_4h = calculate_efficiency_ratio(fallback_closes, min(20, max(1, len(fallback_closes) - 1)))
        chop_4h = calculate_choppiness_index(
            fallback_highs or fallback_closes,
            fallback_lows or fallback_closes,
            fallback_closes,
            14,
        )
        close_ref = fallback_closes[-1] if fallback_closes else 0.0
        ret_7d = None
        ret_14d = None

    if close_ref > ema_4h_50 and ema_4h_20 >= ema_4h_50:
        trend_4h = "BULLISH"
    elif close_ref < ema_4h_50 and ema_4h_20 <= ema_4h_50:
        trend_4h = "BEARISH"
    else:
        trend_4h = "CHOPPY"

    return {
        "ema_4h_20": ema_4h_20,
        "ema_4h_50": ema_4h_50,
        "atr_4h": atr_4h,
        "adx_4h": adx_4h,
        "er_4h": er_4h,
        "chop_4h": chop_4h,
        "trend_4h": trend_4h,
        "ret_7d_vol_adj": ret_7d,
        "ret_14d_vol_adj": ret_14d,
        "donchian_high_20": donchian_high_20,
        "donchian_low_20": donchian_low_20,
        "last_4h_close": last_4h_close,
        "prev_4h_close": prev_4h_close,
        "last_4h_close_ms": last_4h_close_ms,
    }


def apply_cross_sectional_breadth(snapshots: List[Dict[str, Any]]) -> None:
    """Computes universe 4H trend breadth (bullish vs bearish fractions) for Donchian Conditional Filter."""
    valid = [s for s in snapshots if s.get("trend_4h") in ("BULLISH", "BEARISH", "CHOPPY")]
    if len(valid) < 5:
        return
    bull_frac = sum(1 for s in valid if s.get("trend_4h") == "BULLISH") / len(valid)
    bear_frac = sum(1 for s in valid if s.get("trend_4h") == "BEARISH") / len(valid)
    for s in snapshots:
        s["breadth_bull_4h"] = round(bull_frac, 4)
        s["breadth_bear_4h"] = round(bear_frac, 4)


async def fetch_funding_history_zscore(client: Any, symbol: str, current_rate: Optional[float]) -> Optional[float]:
    """Computes 30-day (90 x 8h) funding rate z-score using /fapi/v1/fundingRate with 2h cache."""
    if current_rate is None or not client or not hasattr(client, "_get_session"):
        return None
    sym = str(symbol).upper()
    now_ts = time.time()
    cached = _FUNDING_HIST_CACHE.get(sym)
    rates: List[float] = []
    if cached and (now_ts - cached[0] < 7200.0):
        rates = cached[1]
    else:
        try:
            session = await client._get_session()
            url = f"{client.base_url}/fapi/v1/fundingRate?symbol={sym}&limit=90"
            async with session.get(url, timeout=aiohttp.ClientTimeout(total=5.0)) as resp:
                if resp.status == 200:
                    payload = await resp.json()
                    if isinstance(payload, list):
                        rates = [
                            float(item["fundingRate"])
                            for item in payload
                            if isinstance(item, dict) and item.get("fundingRate") is not None
                        ]
                        if rates:
                            _FUNDING_HIST_CACHE[sym] = (now_ts, rates)
        except Exception:
            return None
    if len(rates) < 10:
        return None
    mu = float(np.mean(rates))
    sd = float(np.std(rates))
    if sd <= 1e-7:
        return 0.0
    return round((float(current_rate) - mu) / sd, 3)


def apply_cross_sectional_rs_ranks(snapshots: List[Dict[str, Any]]) -> None:
    """Assigns cross-sectional relative strength percentile ranks (0..1) across scanned snapshots."""
    valid_14 = [(i, float(s["ret_14d_vol_adj"])) for i, s in enumerate(snapshots) if s.get("ret_14d_vol_adj") is not None]
    if len(valid_14) >= 5:
        sorted_14 = sorted(valid_14, key=lambda x: x[1])
        denom14 = max(1, len(sorted_14) - 1)
        for rank_pos, (idx, _) in enumerate(sorted_14):
            snapshots[idx]["rs_rank_14d"] = round(rank_pos / denom14, 4)

    valid_7 = [(i, float(s["ret_7d_vol_adj"])) for i, s in enumerate(snapshots) if s.get("ret_7d_vol_adj") is not None]
    if len(valid_7) >= 5:
        sorted_7 = sorted(valid_7, key=lambda x: x[1])
        denom7 = max(1, len(sorted_7) - 1)
        for rank_pos, (idx, _) in enumerate(sorted_7):
            snapshots[idx]["rs_rank_7d"] = round(rank_pos / denom7, 4)


async def fetch_funding_rates_map(client: Any) -> Dict[str, float]:
    """Fetches latest perpetual funding rates for all symbols in a single batch call."""
    if not client or not hasattr(client, "_get_session"):
        return {}
    try:
        session = await client._get_session()
        url = f"{client.base_url}/fapi/v1/premiumIndex"
        async with session.get(url, timeout=aiohttp.ClientTimeout(total=5.0)) as resp:
            if resp.status != 200:
                return {}
            payload = await resp.json()
        if isinstance(payload, list):
            return {
                str(item.get("symbol", "")).upper(): float(item.get("lastFundingRate", 0.0))
                for item in payload
                if isinstance(item, dict) and item.get("symbol") and item.get("lastFundingRate") is not None
            }
    except Exception:
        pass
    return {}


def calculate_stoch_rsi(closes: List[float], rsi_period: int = 14, stoch_period: int = 14, k_period: int = 3, d_period: int = 3) -> Tuple[float, float]:
    """Calculates smoothed Stochastic RSI %K and %D with SMA smoothing."""
    rsi_arr = calculate_rsi_series(closes, period=rsi_period)
    if len(rsi_arr) < stoch_period + k_period + d_period:
        return 50.0, 50.0
    
    raw_stoch = []
    for offset in range(k_period + d_period):
        idx = len(rsi_arr) - 1 - offset
        if idx >= stoch_period - 1:
            window = rsi_arr[idx - stoch_period + 1 : idx + 1]
            min_r = min(window)
            max_r = max(window)
            if max_r - min_r <= 1e-9:
                raw_stoch.append(50.0)
            else:
                raw_stoch.append(100.0 * (rsi_arr[idx] - min_r) / (max_r - min_r))
        else:
            raw_stoch.append(50.0)
            
    # Calculate %K smoothed (SMA of raw_stoch over k_period)
    k_series = []
    for i in range(d_period):
        k_val = sum(raw_stoch[i : i + k_period]) / k_period
        k_series.append(k_val)
        
    k = float(k_series[0])
    d = float(sum(k_series[:d_period]) / d_period)
    return k, d


def calculate_bollinger_bands(closes: List[float], period: int = 20, num_std: float = 2.0) -> Tuple[float, float, float, float]:
    """Calculates Bollinger Bands: Middle, Upper, Lower, %B."""
    if len(closes) < period:
        c = closes[-1] if closes else 0.0
        return c, c * 1.02, c * 0.98, 0.5
    win = closes[-period:]
    mid = sum(win) / period
    variance = sum((x - mid) ** 2 for x in win) / period
    std = variance ** 0.5
    upper = mid + num_std * std
    lower = mid - num_std * std
    curr = closes[-1]
    pct_b = (curr - lower) / (upper - lower) if (upper - lower) > 1e-9 else 0.5
    return mid, upper, lower, pct_b


def detect_divergence(closes: List[float], rsi_series: List[float], lookback: int = 25) -> Dict[str, bool]:
    """
    Detects Regular Bullish (Bottom) and Regular Bearish (Top) Divergences with mathematical precision:
    - Bullish: Price makes Lower Low (or tests low) while RSI makes Higher Low (in oversold zone <= 45).
    - Bearish: Price makes Higher High (or tests high) while RSI makes Lower High (in overbought zone >= 55).
    """
    if len(closes) < lookback or len(rsi_series) < lookback:
        return {"bullish_divergence": False, "bearish_divergence": False}
        
    sub_c = closes[-lookback:]
    sub_rsi = rsi_series[-lookback:]
    
    curr_c = sub_c[-1]
    curr_rsi = sub_rsi[-1]
    
    # Exclude the most recent 2 bars to find distinct prior swing point
    prior_c = sub_c[:-2]
    prior_rsi_sub = sub_rsi[:-2]
    if len(prior_c) < 5:
        return {"bullish_divergence": False, "bearish_divergence": False}

    min_idx = int(np.argmin(prior_c))
    max_idx = int(np.argmax(prior_c))
    
    bullish = False
    prior_low_price = prior_c[min_idx]
    prior_low_rsi = prior_rsi_sub[min_idx]
    # Price Lower Low or Double Bottom: curr_c <= prior_low_price * 1.005
    # RSI Higher Low: curr_rsi >= prior_low_rsi + 2.0
    if curr_c <= prior_low_price * 1.005 and curr_rsi >= prior_low_rsi + 2.0 and curr_rsi <= 45.0:
        bullish = True
        
    bearish = False
    prior_high_price = prior_c[max_idx]
    prior_high_rsi = prior_rsi_sub[max_idx]
    # Price Higher High or Double Top: curr_c >= prior_high_price * 0.995
    # RSI Lower High: curr_rsi <= prior_high_rsi - 2.0
    if curr_c >= prior_high_price * 0.995 and curr_rsi <= prior_high_rsi - 2.0 and curr_rsi >= 55.0:
        bearish = True
        
    return {"bullish_divergence": bullish, "bearish_divergence": bearish}


def detect_liquidity_sweep(highs: List[float], lows: List[float], closes: List[float], opens: List[float], lookback: int = 25) -> Dict[str, Any]:
    """
    Detects Liquidity Sweeps (Turtle Soup / Stop Runs):
    Price sweeps beyond previous swing high/low to liquidate stops, but candle body closes back inside the range.
    """
    if len(highs) < lookback + 1:
        return {"bull_sweep": False, "bear_sweep": False, "lower_wick_ratio": 0.0, "upper_wick_ratio": 0.0}
        
    prior_highs = highs[-lookback:-1]
    prior_lows = lows[-lookback:-1]
    
    c_open = opens[-1]
    c_high = highs[-1]
    c_low = lows[-1]
    c_close = closes[-1]
    candle_range = c_high - c_low
    
    if candle_range <= 1e-9:
        return {"bull_sweep": False, "bear_sweep": False, "lower_wick_ratio": 0.0, "upper_wick_ratio": 0.0}
        
    lower_wick = min(c_open, c_close) - c_low
    upper_wick = c_high - max(c_open, c_close)
    lw_ratio = lower_wick / candle_range
    uw_ratio = upper_wick / candle_range
    
    lowest_prior = min(prior_lows)
    highest_prior = max(prior_highs)
    
    # Bullish Bottom Sweep: Pierced prior swing low, closed higher, lower wick >= 35% of candle
    bull_sweep = (c_low < lowest_prior) and (c_close > lowest_prior) and (lw_ratio >= 0.35)
    
    # Bearish Top Sweep: Pierced prior swing high, closed lower, upper wick >= 35% of candle
    bear_sweep = (c_high > highest_prior) and (c_close < highest_prior) and (uw_ratio >= 0.35)
    
    return {
        "bull_sweep": bull_sweep,
        "bear_sweep": bear_sweep,
        "lower_wick_ratio": lw_ratio,
        "upper_wick_ratio": uw_ratio,
        "lowest_prior": lowest_prior,
        "highest_prior": highest_prior,
    }


def detect_order_block(opens: List[float], highs: List[float], lows: List[float], closes: List[float], lookback: int = 25) -> Dict[str, Any]:
    """Detects unmitigated Smart Money Order Blocks (OB) in the recent price structure."""
    if len(closes) < lookback:
        return {"bull_ob": None, "bear_ob": None}
        
    recent_c = closes[-lookback:]
    recent_o = opens[-lookback:]
    recent_h = highs[-lookback:]
    recent_l = lows[-lookback:]
    
    bull_ob = None
    bear_ob = None
    
    # Scan backwards for Bullish Order Block (last down-close before aggressive expansion)
    for i in range(len(recent_c) - 4, 1, -1):
        if recent_c[i] < recent_o[i]:
            expansion = recent_c[i+2] - recent_h[i]
            if expansion > 0 and (recent_c[i+2] - recent_o[i+1]) > 1.3 * (recent_o[i] - recent_c[i]):
                bull_ob = {"top": recent_h[i], "bottom": recent_l[i]}
                break
                
    # Scan backwards for Bearish Order Block (last up-close before aggressive collapse)
    for i in range(len(recent_c) - 4, 1, -1):
        if recent_c[i] > recent_o[i]:
            expansion = recent_l[i] - recent_c[i+2]
            if expansion > 0 and (recent_o[i+1] - recent_c[i+2]) > 1.3 * (recent_c[i] - recent_o[i]):
                bear_ob = {"top": recent_h[i], "bottom": recent_l[i]}
                break
                
    return {"bull_ob": bull_ob, "bear_ob": bear_ob}


def round_to_tick(val: float, tick: float) -> float:
    if tick <= 0:
        return round(val, 6)
    d_val = Decimal(str(val))
    d_tick = Decimal(str(tick))
    return float((d_val / d_tick).quantize(Decimal("1"), rounding=ROUND_HALF_UP) * d_tick)


class QuantumAIEngine:
    """
    Quantum AI Engine 2.0: Multi-Admin & SMC 85%+ Confluence Brain
    Combines:
    1. Smart Money Concepts (Order Blocks, FVGs, Liquidity Sweeps)
    2. Momentum Exhaustion (RSI Regular Divergence, StochRSI Extreme Crossovers)
    3. Volatility Bands (Bollinger Bands +-2 Sigma, %B Exhaustion)
    4. Volume Climax / Absorption (Smart Money Footprint)
    5. Reverse-Engineered Top Telegram Admin Archetypes
    """

    def __init__(self, config: AppConfig, binance_client: Any):
        self.config = config
        self.client = binance_client

    async def get_market_kline_analysis(
        self,
        symbol: str,
        btc_trend_4h: Optional[str] = None,
        funding_rate: Optional[float] = None,
    ) -> Optional[Dict[str, Any]]:
        try:
            session = await self.client._get_session()
            url_1h = f"{self.client.base_url}/fapi/v1/klines?symbol={symbol}&interval=1h&limit=121"
            url_2h = f"{self.client.base_url}/fapi/v1/klines?symbol={symbol}&interval=2h&limit=100"
            url_4h = f"{self.client.base_url}/fapi/v1/klines?symbol={symbol}&interval=4h&limit=120"
            url_1d = f"{self.client.base_url}/fapi/v1/klines?symbol={symbol}&interval=1d&limit=220"

            async def _fetch_json(url: str):
                try:
                    async with session.get(url, timeout=aiohttp.ClientTimeout(total=6.0)) as resp:
                        if resp.status == 200:
                            return await resp.json()
                except Exception:
                    return None
                return None

            klines, klines_2h, klines_4h, klines_1d = await asyncio.gather(
                _fetch_json(url_1h), _fetch_json(url_2h), _fetch_json(url_4h), _fetch_json(url_1d)
            )
            if not klines or len(klines) < 30:
                return None

            completed_1h = filter_closed_klines(klines, fallback_drop_min=50)
            current_p = float(klines[-1][4])

            closes = [float(k[4]) for k in completed_1h]
            highs = [float(k[2]) for k in completed_1h]
            lows = [float(k[3]) for k in completed_1h]
            opens = [float(k[1]) for k in completed_1h]
            volumes = [float(k[5]) for k in completed_1h]

            last_open = opens[-1]
            last_high = highs[-1]
            last_low = lows[-1]
            last_close = closes[-1]
            candle_range = last_high - last_low if last_high > last_low else 1e-6
            upper_wick = last_high - max(last_open, last_close)
            lower_wick = min(last_open, last_close) - last_low
            upper_wick_ratio = upper_wick / candle_range
            lower_wick_ratio = lower_wick / candle_range

            ema20 = calculate_ema(closes, 20)
            ema50 = calculate_ema(closes, 50)
            rsi = calculate_rsi(closes, 14)
            rsi_series = calculate_rsi_series(closes, 14)
            atr = calculate_atr(highs, lows, closes, 14)
            k_stoch, d_stoch = calculate_stoch_rsi(closes)
            mid_bb, upper_bb, lower_bb, pct_b = calculate_bollinger_bands(closes)

            div = detect_divergence(closes, rsi_series)
            sweep = detect_liquidity_sweep(highs, lows, closes, opens)
            ob = detect_order_block(opens, highs, lows, closes)

            # Genuine 2H/4H/1D causal indicators
            bundle_4h = compute_4h_bundle(klines_4h, closes, highs, lows)
            bundle_2h = compute_2h_bundle(klines_2h)
            bundle_1d = compute_1d_bundle(klines_1d)

            vol_ma20 = sum(volumes[-21:-1]) / 20 if len(volumes) >= 21 else volumes[-1]
            vol_ratio = volumes[-1] / vol_ma20 if vol_ma20 > 0 else 1.0

            chg_24 = ((current_p - closes[-24]) / closes[-24]) * 100 if len(closes) >= 24 else ((current_p - closes[0]) / closes[0]) * 100

            # Get symbol tick size for precise price rounding
            tick_size = 0.0001
            try:
                filt = await self.client.get_symbol_filter(symbol)
                if filt and filt.tick_size:
                    tick_size = float(filt.tick_size)
            except Exception:
                pass

            out = {
                "symbol": symbol,
                "current_price": current_p,
                "open": last_open,
                "ema20": ema20,
                "ema50": ema50,
                "ema_4h_20": bundle_4h["ema_4h_20"],
                "ema_4h_50": bundle_4h["ema_4h_50"],
                "atr_4h": bundle_4h["atr_4h"],
                "adx_4h": bundle_4h["adx_4h"],
                "er_4h": bundle_4h["er_4h"],
                "chop_4h": bundle_4h.get("chop_4h"),
                "trend_4h": bundle_4h["trend_4h"],
                "ret_7d_vol_adj": bundle_4h["ret_7d_vol_adj"],
                "ret_14d_vol_adj": bundle_4h["ret_14d_vol_adj"],
                "donchian_high_20": bundle_4h.get("donchian_high_20", 0.0),
                "donchian_low_20": bundle_4h.get("donchian_low_20", 0.0),
                "last_4h_close": bundle_4h.get("last_4h_close", 0.0),
                "prev_4h_close": bundle_4h.get("prev_4h_close", 0.0),
                "last_4h_close_ms": bundle_4h.get("last_4h_close_ms", 0),
                **bundle_2h,
                **bundle_1d,
                "rsi": rsi,
                "rsi_14": rsi,
                "rsi_series": rsi_series,
                "atr": atr,
                "atr_14": atr,
                "k_stoch": k_stoch,
                "d_stoch": d_stoch,
                "mid_bb": mid_bb,
                "upper_bb": upper_bb,
                "lower_bb": lower_bb,
                "pct_b": pct_b,
                "divergence": div,
                "sweep": sweep,
                "order_block": ob,
                "vol_ratio": vol_ratio,
                "upper_wick_ratio": upper_wick_ratio,
                "lower_wick_ratio": lower_wick_ratio,
                "change_24h": chg_24,
                # FIX: Exclude current candle [-1] to eliminate fatal self-referencing lookahead bug
                "recent_high": max(highs[-25:-1]) if len(highs) >= 25 else max(highs[:-1]),
                "recent_low": min(lows[-25:-1]) if len(lows) >= 25 else min(lows[:-1]),
                "last_high": last_high,
                "last_low": last_low,
                "tick_size": tick_size,
            }
            if btc_trend_4h is not None:
                out["btc_trend_4h"] = btc_trend_4h
            if funding_rate is not None:
                out["funding_rate"] = float(funding_rate)
            return out
        except Exception as exc:
            logger.debug("Failed kline analysis for %s: %s", symbol, exc)
            return None

    def evaluate_quantum_85pct_confluence(self, m: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """
        Quantum AI 2.0: 85%+ Multi-Confluence Engine (Bắt Đáy Bắt Đỉnh Chuẩn Xác).
        Requires at least 4 independent confluence factors to trigger an 85%+ confidence setup:
        1. Liquidity Sweep (Turtle Soup / Stop Hunt)
        2. Regular RSI / Momentum Divergence
        3. Bollinger Band +-2 Sigma Exhaustion / Extreme %B
        4. Stochastic RSI Extreme Crossover (< 22 oversold or > 78 overbought)
        5. Smart Money Order Block / EMA50 Key Level Retest
        6. Volume Climax / Absorption
        """
        p = float(m.get("current_price", 0.0))
        ema20 = float(m.get("ema20", p))
        ema50 = float(m.get("ema50", p))
        rsi = float(m.get("rsi", 50.0))
        atr = float(m.get("atr", p * 0.02 if p > 0 else 1.0))
        vol_r = float(m.get("vol_ratio", 1.0))
        lw_r = float(m.get("lower_wick_ratio", 0.0))
        uw_r = float(m.get("upper_wick_ratio", 0.0))
        k_stoch = float(m.get("k_stoch", 50.0))
        pct_b = float(m.get("pct_b", 0.5))
        lower_bb = float(m.get("lower_bb", p * 0.98 if p > 0 else 0.0))
        upper_bb = float(m.get("upper_bb", p * 1.02 if p > 0 else 0.0))
        sym = str(m.get("symbol", "UNKNOWN"))
        tick = float(m.get("tick_size", 0.0001))
        
        div = m.get("divergence", {"bullish_divergence": False, "bearish_divergence": False})
        sweep = m.get("sweep", {"bull_sweep": False, "bear_sweep": False})
        ob = m.get("order_block", {"bull_ob": None, "bear_ob": None})

        if p <= 0 or atr <= 0:
            return None

        trend_4h = m.get("trend_4h", "CHOPPY")

        # ==============================================================
        # 1. 85%+ BOTTOM CATCH (BẮT ĐÁY ĐA HỢP LƯU - LONG)
        # ==============================================================
        # 4H Macro Trend Shield: Chỉ xét bắt đáy LONG khi khung 4H KHÔNG phải là BEARISH
        if trend_4h != "BEARISH":
            # Trend Bias & Falling Knife Shield:
            # Nếu nến 1H đang là xu hướng Giảm mạnh (p < ema20 và ema20 < ema50):
            # BẮT BUỘC phải có Phân kỳ dương RSI HOẶC nến Pinbar rút chân mạnh (lw_r >= 0.40)
            is_strong_downtrend = (p < ema20 and ema20 < ema50)
            has_bull_div = div.get("bullish_divergence", False)
            if not (is_strong_downtrend and not has_bull_div and lw_r < 0.40):
                long_confluences: List[str] = []
                
                # Confluence 1: Stop Hunt Liquidity Sweep of Swing Low (Strict)
                if sweep.get("bull_sweep"):
                    long_confluences.append(f"Quét thanh khoản đáy (Wick={lw_r*100:.0f}%)")
                    
                # Confluence 2: Momentum Exhaustion (GỘP NHÓM ĐỘNG LƯỢNG - LOẠI BỎ HỢP LƯU ẢO)
                if has_bull_div:
                    long_confluences.append(f"Phân kỳ dương RSI (RSI={rsi:.1f})")
                elif rsi <= 35.0 or pct_b <= 0.15 or k_stoch <= 22.0:
                    long_confluences.append(f"Động lượng quá bán cực hạn (RSI={rsi:.1f}, %B={pct_b:.2f})")
                    
                # Confluence 3: Order Block Retest (Smart Money OB thực thụ)
                bull_ob = ob.get("bull_ob")
                if bull_ob and p <= bull_ob["top"] * 1.01 and p >= bull_ob["bottom"] * 0.99:
                    long_confluences.append("Retest Order Block Smart Money tăng giá")
                    
                # Confluence 4: Volume Absorption
                if vol_r >= 1.35:
                    long_confluences.append(f"Volume gom hàng x{vol_r:.1f} lần TB")

                # Confluence 5: Price Action Reversal Candlestick Confirmation (Pinbar >= 40%)
                if lw_r >= 0.40 and p >= m.get("open", p):
                    long_confluences.append(f"Nến xanh rút chân Pinbar hấp thụ (Râu={lw_r*100:.0f}%)")

                if len(long_confluences) >= 4:
                    # Calibrated Confidence: 4 confluences = 85%, 5 confluences = 90%
                    conf = 90 if len(long_confluences) >= 5 else 85
                    
                    # SL strictly below liquidity sweep wick or recent low with safe buffer (min 1.8 ATR)
                    lowest_ref = sweep.get("lowest_prior", p - atr * 1.8)
                    sl_raw = min(m.get("last_low", p - atr * 1.8), lowest_ref, p - atr * 1.8) - (atr * 0.3)
                    sl = round_to_tick(sl_raw, tick)
                    sl_dist = p - sl
                    if sl_dist <= 0 or sl_dist > p * 0.08:
                        sl_dist = max(atr * 1.5, p * 0.02)
                        sl = round_to_tick(p - sl_dist, tick)
                    elif sl_dist < p * 0.018:
                        sl_dist = max(atr * 1.5, p * 0.02)
                        sl = round_to_tick(p - sl_dist, tick)
                        
                    tp1 = round_to_tick(p + (sl_dist * 1.60), tick)
                    tp2 = round_to_tick(p + (sl_dist * 2.80), tick)
                    tp3 = round_to_tick(p + (sl_dist * 4.50), tick)

                    safe_lev = min(20, max(10, int(0.75 / (sl_dist / p))))
                    actual_rr = round(abs(tp2 - p) / max(1e-6, sl_dist), 2)
                    
                    rationale_text = (
                        f"Tín hiệu Bắt Đáy 85%+ (Quantum Confluence {len(long_confluences)}/5 yếu tố): "
                        + " + ".join(long_confluences)
                        + ". Entry tối ưu tại vùng hấp thụ thanh khoản."
                    )
                    return {
                        "has_setup": True,
                        "symbol": sym,
                        "direction": "LONG",
                        "archetype": "SMC_SWEEP_SNIPER" if conf == 90 else "SMC_OB_RETEST",
                        "confidence": conf,
                        "rationale": rationale_text,
                        "entry_price": p,
                        "stop_loss": sl,
                        "take_profit_1": tp1,
                        "take_profit_2": tp2,
                        "take_profit_3": tp3,
                        "estimated_rr": actual_rr,
                        "leverage": safe_lev,
                        "risk_verdict": "APPROVED",
                        "confluences": long_confluences,
                        "source": f"Quantum AI 2.0 (85%+ Bottom Hunter - {len(long_confluences)} Confluences)",
                    }

        # ==============================================================
        # 2. 85%+ TOP CATCH (BẮT ĐỈNH ĐA HỢP LƯU - SHORT)
        # ==============================================================
        # 4H Macro Trend Shield: Chỉ xét bắt đỉnh SHORT khi khung 4H KHÔNG phải là BULLISH
        if trend_4h != "BULLISH":
            # Low-Cap Pump & Whale Volume Climax Shield
            chg_24h = float(m.get("change_24h", 0.0))
            is_pump_climax = (vol_r >= 2.5 and (p >= ema20 or chg_24h >= 10.0))
            is_parabolic = (chg_24h >= 18.0 and not div.get("bearish_divergence"))
            
            # Trend Bias & Parabolic Uptrend Shield:
            # Nếu nến 1H đang là xu hướng Tăng mạnh (p > ema20 và ema20 > ema50):
            # BẮT BUỘC phải có Phân kỳ âm RSI HOẶC nến Pinbar bị đè giá từ chối cực mạnh (uw_r >= 0.40)
            is_strong_uptrend = (p > ema20 and ema20 > ema50)
            has_bear_div = div.get("bearish_divergence", False)
            is_unconfirmed_uptrend = (is_strong_uptrend and not has_bear_div and uw_r < 0.40)

            if not is_pump_climax and not is_parabolic and not is_unconfirmed_uptrend:
                short_confluences: List[str] = []
                
                # Confluence 1: Stop Hunt Liquidity Sweep of Swing High (Strict)
                if sweep.get("bear_sweep"):
                    short_confluences.append(f"Quét thanh khoản đỉnh (Wick={uw_r*100:.0f}%)")
                    
                # Confluence 2: Momentum Exhaustion (GỘP NHÓM ĐỘNG LƯỢNG - LOẠI BỎ HỢP LƯU ẢO)
                if has_bear_div:
                    short_confluences.append(f"Phân kỳ âm RSI đảo chiều (RSI={rsi:.1f})")
                elif rsi >= 65.0 or pct_b >= 0.85 or k_stoch >= 78.0:
                    short_confluences.append(f"Động lượng quá mua cực hạn (RSI={rsi:.1f}, %B={pct_b:.2f})")
                    
                # Confluence 3: Order Block Retest (Smart Money OB thực thụ)
                bear_ob = ob.get("bear_ob")
                if bear_ob and p >= bear_ob["bottom"] * 0.99 and p <= bear_ob["top"] * 1.01:
                    short_confluences.append("Retest Order Block Smart Money xả hàng")
                    
                # Confluence 4: Volume Climax
                if vol_r >= 1.35:
                    short_confluences.append(f"Volume xả đè giá x{vol_r:.1f} lần TB")

                # Confluence 5: Price Action Reversal Candlestick Confirmation (Pinbar >= 40%)
                if uw_r >= 0.40 and p <= m.get("open", p):
                    short_confluences.append(f"Nến đỏ bị từ chối đè giá Pinbar (Râu={uw_r*100:.0f}%)")

                if len(short_confluences) >= 4:
                    # Calibrated Confidence: 4 confluences = 85%, 5 confluences = 90%
                    conf = 90 if len(short_confluences) >= 5 else 85
                    
                    # SL strictly above liquidity sweep wick or recent high with safe buffer (min 1.8 ATR)
                    highest_ref = sweep.get("highest_prior", p + atr * 1.8)
                    sl_raw = max(m.get("last_high", p + atr * 1.8), highest_ref, p + atr * 1.8) + (atr * 0.3)
                    sl = round_to_tick(sl_raw, tick)
                    sl_dist = sl - p
                    if sl_dist <= 0 or sl_dist > p * 0.08:
                        sl_dist = max(atr * 1.5, p * 0.02)
                        sl = round_to_tick(p + sl_dist, tick)
                    elif sl_dist < p * 0.018:
                        sl_dist = max(atr * 1.5, p * 0.02)
                        sl = round_to_tick(p + sl_dist, tick)
                        
                    tp1 = round_to_tick(p - (sl_dist * 1.60), tick)
                    tp2 = round_to_tick(p - (sl_dist * 2.80), tick)
                    tp3 = round_to_tick(p - (sl_dist * 4.50), tick)

                    safe_lev = min(20, max(10, int(0.75 / (sl_dist / p))))
                    actual_rr = round(abs(p - tp2) / max(1e-6, sl_dist), 2)
                    
                    rationale_text = (
                        f"Tín hiệu Bắt Đỉnh 85%+ (Quantum Confluence {len(short_confluences)}/5 yếu tố): "
                        + " + ".join(short_confluences)
                        + ". Entry tối ưu tại vùng suy kiệt lực mua."
                    )
                    return {
                        "has_setup": True,
                        "symbol": sym,
                        "direction": "SHORT",
                        "archetype": "SMC_SWEEP_SNIPER" if conf == 90 else "SMC_OB_RETEST",
                        "confidence": conf,
                        "rationale": rationale_text,
                        "entry_price": p,
                        "stop_loss": sl,
                        "take_profit_1": tp1,
                        "take_profit_2": tp2,
                        "take_profit_3": tp3,
                        "estimated_rr": actual_rr,
                        "leverage": safe_lev,
                        "risk_verdict": "APPROVED",
                        "confluences": short_confluences,
                        "source": f"Quantum AI 2.0 (85%+ Top Hunter - {len(short_confluences)} Confluences)",
                    }

        return None

    def evaluate_admin_archetypes(self, m: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """
        Evaluates market data according to configured CHAMPION architecture:
        - When CHAMP_3SL_CLEAN flags (hybrid_use_2h_trigger / donchian_breakout_enabled) are active:
          Priority: Hybrid 2H->4H Limit Pullback > Donchian20 4H Breakout > 85% Confluence > Legacy (if opted in).
        - Otherwise preserves legacy 85% Confluence > Hybrid Pullback ordering.
        """
        exec_cfg = getattr(self.config, "execution", None)
        champ_order = bool(
            getattr(exec_cfg, "hybrid_use_2h_trigger", False)
            or getattr(exec_cfg, "donchian_breakout_enabled", False)
        )
        if champ_order:
            hybrid_setup = self.evaluate_hybrid_limit_pullback(m)
            if hybrid_setup and hybrid_setup.get("has_setup"):
                return hybrid_setup
            don_setup = self.evaluate_donchian20_4h_breakout(m)
            if don_setup and don_setup.get("has_setup"):
                return don_setup
            return None
        else:
            # --- PRIORITY 1: 85%+ Multi-Confluence Setup ---
            confluence_setup = self.evaluate_quantum_85pct_confluence(m)
            if confluence_setup and confluence_setup.get("has_setup"):
                return confluence_setup

            # --- PRIORITY 2: Empirically Verified Hybrid Limit Pullback ---
            hybrid_setup = self.evaluate_hybrid_limit_pullback(m)
            if hybrid_setup and hybrid_setup.get("has_setup"):
                return hybrid_setup

        # --- PRIORITY 3 (OPT-IN ONLY): Legacy Taker Breakout / Pullback Archetypes ---
        # Empirically disabled by default after 12M walk-forward proved negative expectancy & high fee drag.
        enable_legacy = bool(getattr(getattr(self.config, "execution", None), "enable_legacy_breakout_chasers", False))
        if not enable_legacy:
            return None

        p = float(m.get("current_price", 0.0))
        ema20 = float(m.get("ema20", p))
        ema50 = float(m.get("ema50", p))
        rsi = float(m.get("rsi", 50.0))
        atr = float(m.get("atr", p * 0.02 if p > 0 else 1.0))
        vol_r = float(m.get("vol_ratio", 1.0))
        lw_r = float(m.get("lower_wick_ratio", 0.0))
        uw_r = float(m.get("upper_wick_ratio", 0.0))
        chg = float(m.get("change_24h", 0.0))
        sym = str(m.get("symbol", "UNKNOWN"))
        tick = float(m.get("tick_size", 0.0001))

        if p <= 0 or atr <= 0:
            return None

        trend_4h = m.get("trend_4h", "CHOPPY")

        # ARCHETYPE 1: WHALES CIRCLE (Trend Pullback + Wick Absorption)
        # Bullish Pullback
        if p > ema50 and ema20 > ema50 and 39.0 <= rsi <= 52.0 and lw_r >= 0.28:
            if trend_4h == "BEARISH":
                return None
            sl_dist = max(atr * 1.3, p * 0.018)
            sl = round_to_tick(p - sl_dist, tick)
            tp1 = round_to_tick(p + (sl_dist * 1.60), tick)
            tp2 = round_to_tick(p + (sl_dist * 2.80), tick)
            tp3 = round_to_tick(p + (sl_dist * 4.50), tick)
            conf = 90 if trend_4h == "BULLISH" else 88
            return {
                "has_setup": True,
                "symbol": sym,
                "direction": "LONG",
                "archetype": "TREND_CONTINUATION",
                "confidence": conf,
                "rationale": f"Mô phỏng Whales Circle: Xu hướng Tăng khung 1h, nến rút chân mạnh (Râu dưới {lw_r*100:.0f}%), RSI={rsi:.1f} chuẩn bị bật tăng từ hỗ trợ EMA50.",
                "entry_price": p,
                "stop_loss": sl,
                "take_profit_1": tp1,
                "take_profit_2": tp2,
                "take_profit_3": tp3,
                "estimated_rr": round(2.0 / 1.0, 2),
                "leverage": 20,
                "risk_verdict": "APPROVED",
                "source": "Quantum AI (WHALES_CIRCLE)",
            }

        # Bearish Pullback
        if p < ema50 and ema20 < ema50 and 48.0 <= rsi <= 61.0 and uw_r >= 0.28:
            if vol_r >= 2.5 or chg >= 15.0 or trend_4h == "BULLISH":
                return None
            sl_dist = max(atr * 1.3, p * 0.018)
            sl = round_to_tick(p + sl_dist, tick)
            tp1 = round_to_tick(p - (sl_dist * 1.60), tick)
            tp2 = round_to_tick(p - (sl_dist * 2.80), tick)
            tp3 = round_to_tick(p - (sl_dist * 4.50), tick)
            conf = 90 if trend_4h == "BEARISH" else 88
            return {
                "has_setup": True,
                "symbol": sym,
                "direction": "SHORT",
                "archetype": "TREND_CONTINUATION",
                "confidence": conf,
                "rationale": f"Mô phỏng Whales Circle: Xu hướng Giảm khung 1h, nến bị từ chối đè giá (Râu trên {uw_r*100:.0f}%), RSI={rsi:.1f} suy kiệt tại cản EMA50.",
                "entry_price": p,
                "stop_loss": sl,
                "take_profit_1": tp1,
                "take_profit_2": tp2,
                "take_profit_3": tp3,
                "estimated_rr": round(2.0 / 1.0, 2),
                "leverage": 20,
                "risk_verdict": "APPROVED",
                "source": "Quantum AI (WHALES_CIRCLE)",
            }

        # ARCHETYPE 2: COIN CHIEF (Volume Expansion Breakout)
        if vol_r >= 1.6:
            # Bullish Breakout
            if p >= m.get("recent_high", p) * 0.995 and rsi >= 56.0 and ema20 >= ema50 and trend_4h != "BEARISH":
                sl_dist = max(atr * 1.2, p * 0.018)
                sl = round_to_tick(p - sl_dist, tick)
                tp1 = round_to_tick(p + (sl_dist * 1.60), tick)
                tp2 = round_to_tick(p + (sl_dist * 2.80), tick)
                tp3 = round_to_tick(p + (sl_dist * 4.50), tick)
                return {
                    "has_setup": True,
                    "symbol": sym,
                    "direction": "LONG",
                    "archetype": "SMC_OB_RETEST",
                    "confidence": 85,
                    "rationale": f"Mô phỏng Admin Coin Chief: Phá vỡ đỉnh 24h với Volume đột biến x{vol_r:.1f} lần trung bình, RSI={rsi:.1f} bùng nổ xung lực mua.",
                    "entry_price": p,
                    "stop_loss": sl,
                    "take_profit_1": tp1,
                    "take_profit_2": tp2,
                    "take_profit_3": tp3,
                    "estimated_rr": round(2.0 / 1.0, 2),
                    "leverage": 20,
                    "risk_verdict": "APPROVED",
                    "source": "Quantum AI (COIN_CHIEF)",
                }
            # Bearish Breakdown
            if p <= m.get("recent_low", p) * 1.005 and rsi <= 44.0 and ema20 <= ema50 and trend_4h != "BULLISH":
                sl_dist = max(atr * 1.2, p * 0.018)
                sl = round_to_tick(p + sl_dist, tick)
                tp1 = round_to_tick(p - (sl_dist * 1.60), tick)
                tp2 = round_to_tick(p - (sl_dist * 2.80), tick)
                tp3 = round_to_tick(p - (sl_dist * 4.50), tick)
                return {
                    "has_setup": True,
                    "symbol": sym,
                    "direction": "SHORT",
                    "archetype": "SMC_OB_RETEST",
                    "confidence": 85,
                    "rationale": f"Mô phỏng Admin Coin Chief & Crypto Leopard: Thủng đáy 24h với Volume bán xả lớn x{vol_r:.1f} lần trung bình, RSI={rsi:.1f} gãy hỗ trợ.",
                    "entry_price": p,
                    "stop_loss": sl,
                    "take_profit_1": tp1,
                    "take_profit_2": tp2,
                    "take_profit_3": tp3,
                    "estimated_rr": round(2.0 / 1.0, 2),
                    "leverage": 20,
                    "risk_verdict": "APPROVED",
                    "source": "Quantum AI (COIN_CHIEF)",
                }

        # ARCHETYPE 3: MERMAID_MEAN_REVERSION DEPRECATED (Stress-test winrate 15.4% - Discarded to preserve capital)
        # Bắt dao rơi RSI đơn thuần bị loại bỏ hoàn toàn để bảo vệ 100% kỷ luật bảo toàn vốn.
        return None

    def _check_chop_taker_filters(self, m: Dict[str, Any], direction: str) -> bool:
        """
        Empirically verified Chrome/Walk-Forward Edge Filters:
        1. Dreiss Choppiness Index (4H CHOP_14 < threshold, default 55.0): skips sideways ranges.
        2. True Taker Buy/Sell Volume Flow (2H klines[9] / klines[5]): blocks counter-flow traps.
        Safely skips gating when synthetic fixtures omit chop_4h or taker_buy_ratio_2h.
        """
        exec_cfg = getattr(self.config, "execution", None)
        if bool(getattr(exec_cfg, "choppiness_filter_enabled", False)):
            chop_4h = m.get("chop_4h")
            max_chop = float(getattr(exec_cfg, "choppiness_max_threshold", 55.0) or 55.0)
            if chop_4h is not None and float(chop_4h) >= max_chop:
                return False

        if bool(getattr(exec_cfg, "taker_flow_filter_enabled", False)):
            tb_ratio = m.get("taker_buy_ratio_2h")
            tb_z = m.get("taker_flow_z_2h")
            if tb_ratio is not None:
                ratio_val = float(tb_ratio)
                z_val = float(tb_z) if tb_z is not None else None
                if direction == "LONG":
                    if ratio_val < 0.49 or (z_val is not None and z_val <= -0.5):
                        return False
                elif direction == "SHORT":
                    if ratio_val > 0.51 or (z_val is not None and z_val >= 0.5):
                        return False
        return True

    @staticmethod
    def _format_flow_tags(m: Dict[str, Any]) -> str:
        """Formats CHOP14 (4H) and 2H Taker Flow tags concisely for setup rationale."""
        parts: List[str] = []
        if m.get("chop_4h") is not None:
            parts.append(f"CHOP4={float(m['chop_4h']):.1f}")
        if m.get("taker_buy_ratio_2h") is not None:
            z_part = f" z={float(m['taker_flow_z_2h']):+.1f}" if m.get("taker_flow_z_2h") is not None else ""
            parts.append(f"TakerBuy={float(m['taker_buy_ratio_2h']) * 100.0:.1f}%{z_part}")
        return (", " + ", ".join(parts)) if parts else ""

    def evaluate_hybrid_limit_pullback(self, m: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """
        Empirically verified Cross-Sectional Relative Strength + 4H Trend Limit-Pullback engine.
        Integrates 12-month walk-forward findings:
        - Genuine 4H trend structure + ADX >= 18.0 (avoids chop whipsaws)
        - Strict BTC 4H macro regime alignment (Longs only in BTC BULLISH, Shorts only in BTC BEARISH)
        - Cross-Sectional Relative Strength filter (Long Top-30% Leaders, Short Bottom-30% Laggards)
        - Perpetual Funding Rate crowding guard (blocks over-crowded squeeze traps)
        - Maker LIMIT pullback zone + Zero-Liq ATR stop + 1.6R / 2.8R / 4.5R TP targets
        """
        p = float(m.get("current_price", 0.0))
        ema20 = float(m.get("ema20", p))
        ema50 = float(m.get("ema50", p))
        ema_4h_20 = float(m.get("ema_4h_20", ema20))
        ema_4h_50 = float(m.get("ema_4h_50", ema50))
        rsi = float(m.get("rsi", 50.0))
        atr = float(m.get("atr", p * 0.02 if p > 0 else 1.0))
        atr_4h = float(m.get("atr_4h", 0.0) or 0.0)
        adx_4h = m.get("adx_4h")
        vol_r = float(m.get("vol_ratio", 1.0))
        chg = float(m.get("change_24h", 0.0))
        ob = m.get("order_block", {}) or {}
        sym = str(m.get("symbol", "UNKNOWN")).upper()
        tick = float(m.get("tick_size", 0.0001))
        trend_4h = str(m.get("trend_4h", "CHOPPY")).upper()
        btc_trend_4h = m.get("btc_trend_4h")
        rs14 = m.get("rs_rank_14d")
        rs7 = m.get("rs_rank_7d")
        funding_rate = m.get("funding_rate")
        funding_z = m.get("funding_z")

        exec_cfg = getattr(self.config, "execution", None)
        champ_order = bool(
            getattr(exec_cfg, "hybrid_use_2h_trigger", False)
            or getattr(exec_cfg, "donchian_breakout_enabled", False)
        )
        if champ_order and not bool(getattr(exec_cfg, "champ_allow_btc_trade", False)) and sym == "BTCUSDT":
            return None

        if p <= 0 or atr <= 0 or trend_4h not in ("BULLISH", "BEARISH"):
            return None
        if vol_r >= 2.8 or abs(chg) >= 16.0:
            return None
        if adx_4h is not None and float(adx_4h) < 18.0:
            return None

        direction = "LONG" if trend_4h == "BULLISH" else "SHORT"
        if btc_trend_4h is not None and sym != "BTCUSDT":
            btc_t = str(btc_trend_4h).upper()
            if direction == "LONG" and btc_t != "BULLISH":
                return None
            if direction == "SHORT" and btc_t != "BEARISH":
                return None

        if rs14 is not None and sym != "BTCUSDT":
            r14 = float(rs14)
            r7 = float(rs7) if rs7 is not None else r14
            if direction == "LONG" and (r14 < 0.70 or r7 < 0.50):
                return None
            if direction == "SHORT" and (r14 > 0.30 or r7 > 0.50):
                return None

        if funding_rate is not None:
            fr = float(funding_rate)
            fz = float(funding_z) if funding_z is not None else 0.0
            if direction == "LONG" and (fr >= 0.0005 or fz >= 2.2):
                return None
            if direction == "SHORT" and (fr <= -0.00035 or fz <= -2.0):
                return None

        if not self._check_chop_taker_filters(m, direction):
            return None

        exec_cfg = getattr(self.config, "execution", None)
        use_2h = bool(getattr(exec_cfg, "hybrid_use_2h_trigger", False))
        ema_2h_20 = float(m.get("ema_2h_20", 0.0) or 0.0)
        ema_2h_50 = float(m.get("ema_2h_50", 0.0) or 0.0)
        rsi_2h = float(m.get("rsi_2h", rsi) or rsi)
        atr_2h = float(m.get("atr_2h", 0.0) or 0.0)
        knife_drop = float(m.get("knife_2h_drop_atr", 0.0) or 0.0)
        knife_spike = float(m.get("knife_2h_spike_atr", 0.0) or 0.0)
        bar2h_close = float(m.get("bar2h_close", p) or p)

        # 1D Soft Gate (0.98 / 1.02 tolerance around 1D EMA200)
        if use_2h:
            close_1d = float(m.get("close_1d", 0.0) or 0.0)
            ema_1d_200 = float(m.get("ema_1d_200", 0.0) or 0.0)
            btc_c1d = float(m.get("btc_close_1d", 0.0) or 0.0)
            btc_e1d = float(m.get("btc_ema_1d_200", 0.0) or 0.0)
            if direction == "LONG":
                if close_1d > 0 and ema_1d_200 > 0 and close_1d < ema_1d_200 * 0.98:
                    return None
                if sym != "BTCUSDT" and btc_c1d > 0 and btc_e1d > 0 and btc_c1d < btc_e1d * 0.98:
                    return None
                if atr_2h > 0 and (knife_drop >= 1.5 or (ema_2h_20 > 0 and bar2h_close < ema_2h_20 and rsi_2h < 35.0 and knife_drop >= 1.1)):
                    return None
            else:
                if close_1d > 0 and ema_1d_200 > 0 and close_1d > ema_1d_200 * 1.02:
                    return None
                if sym != "BTCUSDT" and btc_c1d > 0 and btc_e1d > 0 and btc_c1d > btc_e1d * 1.02:
                    return None
                if atr_2h > 0 and (knife_spike >= 1.5 or (ema_2h_20 > 0 and bar2h_close > ema_2h_20 and rsi_2h > 65.0 and knife_spike >= 1.1)):
                    return None

        candidates: List[float] = []
        trig_ema20 = ema_2h_20 if (use_2h and ema_2h_20 > 0) else ema20
        trig_ema50 = ema_2h_50 if (use_2h and ema_2h_50 > 0) else ema50
        trig_rsi = rsi_2h if (use_2h and m.get("rsi_2h") is not None) else rsi

        if direction == "LONG":
            if trig_ema20 < trig_ema50 * 0.996 or p <= ema_4h_50 or not (35.0 <= trig_rsi <= 65.0):
                return None
            for lvl in (trig_ema20, ema_4h_20, trig_ema50, ema20, ema50):
                if lvl > 0 and p * 0.975 <= lvl <= p * 0.9965:
                    candidates.append(lvl)
            bull_ob = ob.get("bull_ob")
            if isinstance(bull_ob, dict) and bull_ob.get("top"):
                ob_top = float(bull_ob["top"])
                if p * 0.975 <= ob_top <= p * 0.9965:
                    candidates.append(ob_top)
            if not candidates:
                return None
            entry_raw = max(candidates)
        else:
            if trig_ema20 > trig_ema50 * 1.004 or p >= ema_4h_50 or not (35.0 <= trig_rsi <= 65.0):
                return None
            for lvl in (trig_ema20, ema_4h_20, trig_ema50, ema20, ema50):
                if lvl > 0 and p * 1.0035 <= lvl <= p * 1.025:
                    candidates.append(lvl)
            bear_ob = ob.get("bear_ob")
            if isinstance(bear_ob, dict) and bear_ob.get("bottom"):
                ob_bot = float(bear_ob["bottom"])
                if p * 1.0035 <= ob_bot <= p * 1.025:
                    candidates.append(ob_bot)
            if not candidates:
                return None
            entry_raw = min(candidates)

        entry = round_to_tick(entry_raw, tick)
        if entry <= 0:
            return None

        sl_ref_atr = atr_4h * 1.7 if atr_4h > 0 else atr * 1.5
        sl_dist = min(entry * 0.055, max(sl_ref_atr, atr * 1.5, entry * 0.02))
        if sl_dist <= 0:
            return None

        mult = 1.0 if direction == "LONG" else -1.0
        sl = round_to_tick(entry - mult * sl_dist, tick)
        tp1 = round_to_tick(entry + mult * (sl_dist * 1.60), tick)
        tp2 = round_to_tick(entry + mult * (sl_dist * 2.80), tick)
        tp3 = round_to_tick(entry + mult * (sl_dist * 4.50), tick)

        actual_sl_dist = abs(entry - sl)
        if actual_sl_dist <= 0:
            return None

        safe_lev = min(20, max(5, int(0.75 / (actual_sl_dist / entry))))
        estimated_rr = round(abs(tp2 - entry) / actual_sl_dist, 2)
        if estimated_rr < 1.8:
            return None

        rs_edge = 0.0
        if rs14 is not None:
            r14_f = float(rs14)
            rs_edge = (r14_f if direction == "LONG" else (1.0 - r14_f)) * 4.0
        adx_edge = min(2.0, max(0.0, (float(adx_4h) - 18.0) / 10.0)) if adx_4h is not None else 0.0
        conf = min(94, max(86, int(round(88 + rs_edge + adx_edge - 2.0))))
        if conf < 86:
            conf = 86

        pullback_pct = abs(p - entry) / p * 100.0
        rs_label = f", RS14={float(rs14)*100:.0f}%" if rs14 is not None else ""
        flow_tags = self._format_flow_tags(m)
        tf_tag = "2H->4H" if use_2h else "4H"
        setup_out: Dict[str, Any] = {
            "has_setup": True,
            "symbol": sym,
            "direction": direction,
            "archetype": "HYBRID_EMA_LIMIT_PULLBACK",
            "entry_order_type": "LIMIT",
            "spot_reference_price": p,
            "confidence": conf,
            "rationale": (
                f"Hybrid RS Limit Pullback ({tf_tag} {trend_4h}{rs_label}{flow_tags}): Đặt Maker Limit hồi {pullback_pct:.2f}% "
                f"tại vùng hợp lưu EMA (Entry={entry}, RSI={trig_rsi:.1f}, R:R={estimated_rr:.1f}x)."
            ),
            "entry_price": entry,
            "stop_loss": sl,
            "take_profit_1": tp1,
            "take_profit_2": tp2,
            "take_profit_3": tp3,
            "estimated_rr": estimated_rr,
            "leverage": safe_lev,
            "tp1_pct_override": 35.0,
            "entry_ttl_seconds": int(getattr(exec_cfg, "ai_pullback_entry_ttl_seconds", 36000) or 36000),
            "risk_verdict": "APPROVED",
            "source": "Quantum AI (HYBRID_IKAR_PULLBACK)",
            "quote_volume_24h": float(m.get("quote_volume_24h", 0.0) or 0.0),
        }
        if m.get("chop_4h") is not None:
            setup_out["chop_4h"] = m.get("chop_4h")
        if m.get("taker_buy_ratio_2h") is not None:
            setup_out["taker_buy_ratio_2h"] = m.get("taker_buy_ratio_2h")
        return apply_soft_oi_telemetry(
            setup_out,
            m.get("oi_24h_pct"),
            enabled=bool(getattr(exec_cfg, "soft_oi_bonus_enabled", False)),
        )

    def evaluate_donchian20_4h_breakout(self, m: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """
        CHAMP_3SL_CLEAN Dual-Engine Momentum Sleeve:
        - Conditional 1D Trend Filter: adx_1d >= 26 & er_1d >= 0.25 & 4H breadth >= 30%
        - Closed 4H close breaks 20-bar 4H Donchian channel with Maker Limit pullback (12h TTL)
        - Exit: 40% @ 1.8R, 30% @ 3.2R, 30% @ 5.5R + 4H Chandelier (4.0 * ATR4) runner
        """
        exec_cfg = getattr(self.config, "execution", None)
        if not bool(getattr(exec_cfg, "donchian_breakout_enabled", False)):
            return None

        sym = str(m.get("symbol", "UNKNOWN")).upper()
        if not bool(getattr(exec_cfg, "champ_allow_btc_trade", False)) and sym == "BTCUSDT":
            return None

        p = float(m.get("current_price", 0.0) or 0.0)
        atr_4h = float(m.get("atr_4h", 0.0) or 0.0)
        d_hi = float(m.get("donchian_high_20", 0.0) or 0.0)
        d_lo = float(m.get("donchian_low_20", 0.0) or 0.0)
        last_4h = float(m.get("last_4h_close", 0.0) or 0.0)
        prev_4h = float(m.get("prev_4h_close", 0.0) or 0.0)
        adx_4h = m.get("adx_4h")
        er_4h = m.get("er_4h")
        adx_1d = m.get("adx_1d")
        er_1d = m.get("er_1d")
        trend_4h = str(m.get("trend_4h", "CHOPPY")).upper()
        btc_trend_4h = m.get("btc_trend_4h")
        rs14 = m.get("rs_rank_14d")
        funding_rate = m.get("funding_rate")
        funding_z = m.get("funding_z")
        tick = float(m.get("tick_size", 0.0001) or 0.0001)

        if p <= 0 or atr_4h <= 0 or d_hi <= 0 or d_lo <= 0 or last_4h <= 0:
            return None
        if adx_4h is not None:
            if float(adx_4h) < 20.0:
                return None
        elif adx_1d is None or er_1d is None or float(adx_1d) < 26.0 or float(er_1d) < 0.25:
            return None

        direction: Optional[str] = None
        if last_4h > d_hi and trend_4h == "BULLISH" and (prev_4h <= 0.0 or prev_4h <= d_hi):
            direction = "LONG"
        elif last_4h < d_lo and trend_4h == "BEARISH" and (prev_4h <= 0.0 or prev_4h >= d_lo):
            direction = "SHORT"
        if not direction:
            return None

        b_bull = m.get("breadth_bull_4h")
        b_bear = m.get("breadth_bear_4h")
        if direction == "LONG" and b_bull is not None and float(b_bull) < 0.30:
            return None
        if direction == "SHORT" and b_bear is not None and float(b_bear) < 0.30:
            return None

        # Conditional BTC 1D EMA50 macro filter: require strong 4H ADX/ER when 1D macro opposes breakout
        btc_c1d = float(m.get("btc_close_1d", 0.0) or 0.0)
        btc_e50_1d = float(m.get("btc_ema_1d_50", 0.0) or m.get("btc_ema_1d_200", 0.0) or 0.0)
        opposing_1d = (
            (direction == "LONG" and btc_c1d > 0 and btc_e50_1d > 0 and btc_c1d < btc_e50_1d * 0.98)
            or (direction == "SHORT" and btc_c1d > 0 and btc_e50_1d > 0 and btc_c1d > btc_e50_1d * 1.02)
        )
        if opposing_1d:
            eff_adx = float(adx_4h) if adx_4h is not None else float(adx_1d or 0.0)
            eff_er = float(er_4h) if er_4h is not None else float(er_1d or 0.0)
            if eff_adx < 26.0 or eff_er < 0.25:
                return None

        if btc_trend_4h is not None and sym != "BTCUSDT":
            if direction == "LONG" and str(btc_trend_4h).upper() != "BULLISH":
                return None
            if direction == "SHORT" and str(btc_trend_4h).upper() != "BEARISH":
                return None

        if rs14 is not None and sym != "BTCUSDT":
            r14 = float(rs14)
            if direction == "LONG" and r14 < 0.55:
                return None
            if direction == "SHORT" and r14 > 0.45:
                return None

        if funding_rate is not None:
            fr = float(funding_rate)
            fz = float(funding_z) if funding_z is not None else 0.0
            if direction == "LONG" and (fr >= 0.0005 or fz >= 2.2):
                return None
            if direction == "SHORT" and (fr <= -0.00035 or fz <= -2.0):
                return None

        if not self._check_chop_taker_filters(m, direction):
            return None

        if direction == "LONG":
            raw_entry = min(p * 0.997, max(d_hi, p - 0.35 * atr_4h))
            if raw_entry >= p * 0.9975:
                raw_entry = p * 0.997
        else:
            raw_entry = max(p * 1.003, min(d_lo, p + 0.35 * atr_4h))
            if raw_entry <= p * 1.0025:
                raw_entry = p * 1.003

        entry = round_to_tick(raw_entry, tick)
        if entry <= 0:
            return None

        sl_dist = min(entry * 0.06, max(atr_4h * 2.0, entry * 0.02))
        mult = 1.0 if direction == "LONG" else -1.0
        sl = round_to_tick(entry - mult * sl_dist, tick)
        tp1 = round_to_tick(entry + mult * (sl_dist * 1.80), tick)
        tp2 = round_to_tick(entry + mult * (sl_dist * 3.20), tick)
        tp3 = round_to_tick(entry + mult * (sl_dist * 5.50), tick)

        actual_sl_dist = abs(entry - sl)
        if actual_sl_dist <= 0:
            return None
        safe_lev = min(20, max(5, int(0.75 / (actual_sl_dist / entry))))
        estimated_rr = round(abs(tp2 - entry) / actual_sl_dist, 2)
        if estimated_rr < 2.0:
            return None

        flow_tags = self._format_flow_tags(m)
        adx_lbl = float(adx_4h) if adx_4h is not None else float(adx_1d or 0.0)
        er_lbl = float(er_4h) if er_4h is not None else float(er_1d or 0.0)
        setup_out: Dict[str, Any] = {
            "has_setup": True,
            "symbol": sym,
            "direction": direction,
            "archetype": "DONCHIAN_20_4H_BREAKOUT",
            "entry_order_type": "LIMIT",
            "spot_reference_price": p,
            "confidence": 89,
            "rationale": (
                f"Donchian20 4H Breakout (ADX4={adx_lbl:.1f}, ER4={er_lbl:.2f}{flow_tags}): "
                f"Đặt Maker Limit tại {entry} (SL={sl}, TP1 40%@1.8R + Chandelier 4.0*ATR4)."
            ),
            "entry_price": entry,
            "stop_loss": sl,
            "take_profit_1": tp1,
            "take_profit_2": tp2,
            "take_profit_3": tp3,
            "estimated_rr": estimated_rr,
            "leverage": safe_lev,
            "tp1_pct_override": 40.0,
            "entry_ttl_seconds": int(getattr(exec_cfg, "ai_donchian_entry_ttl_seconds", 43200) or 43200),
            "last_4h_close_ms": int(m.get("last_4h_close_ms", 0) or 0),
            "risk_verdict": "APPROVED",
            "source": "Quantum AI (DONCHIAN_20_4H)",
            "quote_volume_24h": float(m.get("quote_volume_24h", 0.0) or 0.0),
        }
        if m.get("chop_4h") is not None:
            setup_out["chop_4h"] = m.get("chop_4h")
        if m.get("taker_buy_ratio_2h") is not None:
            setup_out["taker_buy_ratio_2h"] = m.get("taker_buy_ratio_2h")
        return apply_soft_oi_telemetry(
            setup_out,
            m.get("oi_24h_pct"),
            enabled=bool(getattr(exec_cfg, "soft_oi_bonus_enabled", False)),
        )

    async def scan_market_quantum(self, limit: int = 60) -> List[Dict[str, Any]]:
        """Scans liquid Binance Futures pairs with cross-sectional RS & BTC macro context."""
        try:
            tickers = await self.client._request("GET", "/fapi/v1/ticker/24hr")
            usdt_pairs = [
                t["symbol"] for t in tickers
                if t["symbol"].endswith("USDT") and float(t.get("quoteVolume", 0)) >= 15_000_000
            ]
            vol_map = {t["symbol"]: float(t.get("quoteVolume", 0)) for t in tickers if isinstance(t, dict) and t.get("symbol")}
            usdt_pairs.sort(key=lambda s: vol_map.get(s, 0.0), reverse=True)
            target_symbols = usdt_pairs[:limit]
        except Exception as exc:
            logger.error("Error fetching tickers: %s", exc)
            return []

        funding_map = await fetch_funding_rates_map(self.client)
        btc_snap = await self.get_market_kline_analysis("BTCUSDT")
        btc_trend_4h = btc_snap.get("trend_4h") if btc_snap else None

        snapshots: List[Dict[str, Any]] = []
        for sym in target_symbols:
            m = btc_snap if (sym == "BTCUSDT" and btc_snap) else await self.get_market_kline_analysis(sym)
            if not m:
                continue
            m["quote_volume_24h"] = vol_map.get(sym, 0.0)
            if btc_trend_4h is not None:
                m["btc_trend_4h"] = btc_trend_4h
            if btc_snap and btc_snap.get("close_1d") and btc_snap.get("ema_1d_200"):
                m["btc_close_1d"] = btc_snap["close_1d"]
                m["btc_ema_1d_200"] = btc_snap["ema_1d_200"]
            if btc_snap and btc_snap.get("ema_1d_50"):
                m["btc_ema_1d_50"] = btc_snap["ema_1d_50"]
            if sym in funding_map:
                m["funding_rate"] = funding_map[sym]
                m["funding_z"] = await fetch_funding_history_zscore(self.client, sym, funding_map[sym])
            snapshots.append(m)
            await asyncio.sleep(0.02)

        apply_cross_sectional_rs_ranks(snapshots)
        apply_cross_sectional_breadth(snapshots)

        soft_oi_enabled = bool(getattr(getattr(self.config, "execution", None), "soft_oi_bonus_enabled", False))
        results: List[Dict[str, Any]] = []
        for m in snapshots:
            setup = self.evaluate_admin_archetypes(m)
            if setup and setup.get("has_setup"):
                if soft_oi_enabled and "oi_24h_pct" not in setup:
                    oi_24h = await fetch_oi_24h_change_pct(self.client, setup["symbol"])
                    apply_soft_oi_telemetry(setup, oi_24h, enabled=True)
                results.append(setup)

        results.sort(key=lambda x: (x.get("confidence", 0), x.get("estimated_rr", 0)), reverse=True)
        return results
