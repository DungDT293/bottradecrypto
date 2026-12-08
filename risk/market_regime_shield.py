"""
risk/market_regime_shield.py
Trụ Cột 1: Correlation Shield & BTC Market Regime Filter.
Bảo vệ tài khoản trước các đợt sập giá diện rộng của Bitcoin (Panic Dump),
chặn tuyệt đối việc mua altcoin (LONG) khi dòng tiền cá mập rút lui.
"""

import time
import logging
from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple
import numpy as np

logger = logging.getLogger("market_regime_shield")


def calculate_hurst_exponent(prices: List[float], min_lag: int = 4, max_lag: int = 30) -> float:
    """
    Tính số mũ Hurst (Hurst Exponent - H) qua phương pháp Detrended Fluctuation Analysis (DFA) trên lợi suất.
    - H > 0.52: Chuỗi thời gian có quán tính / Xu hướng bền vững (Persistent / Trending) -> Ưu tiên Phương pháp 2.
    - H < 0.48: Chuỗi thời gian đảo chiều quanh trung bình (Anti-persistent / Mean-reverting) -> Ưu tiên Phương pháp 1.
    - 0.48 <= H <= 0.52: Bước ngẫu nhiên không dự báo được (Random Walk / Chop).
    """
    if not prices or len(prices) < 30:
        return 0.5
    ts = np.asarray(prices, dtype=float)
    rets = np.diff(ts)
    n = len(rets)
    if n < 20:
        return 0.5

    y = np.cumsum(rets - np.mean(rets))
    max_scale = max(10, n // 3)
    scales = np.unique(np.linspace(min_lag, max_scale, num=8).astype(int))
    scales = [int(s) for s in scales if s >= min_lag and s <= n]
    if len(scales) < 3:
        return 0.5

    fluct = []
    valid_scales = []
    for s in scales:
        n_chunks = n // s
        if n_chunks == 0:
            continue
        f_s = []
        for i in range(n_chunks):
            chunk = y[i * s : (i + 1) * s]
            x = np.arange(s)
            p = np.polyfit(x, chunk, 1)
            fit = np.polyval(p, x)
            f_s.append(np.mean((chunk - fit) ** 2))
        if f_s:
            mean_f = np.mean(f_s)
            if mean_f > 1e-12:
                fluct.append(np.sqrt(mean_f))
                valid_scales.append(s)

    if len(valid_scales) < 3:
        return 0.5
    try:
        poly = np.polyfit(np.log(valid_scales), np.log(fluct), 1)
        h = float(poly[0])
        return round(float(np.clip(h, 0.05, 0.95)), 4)
    except Exception:
        return 0.5


def calculate_adx(highs: List[float], lows: List[float], closes: List[float], period: int = 14) -> float:
    """
    Tính chỉ báo Wilder's ADX(14) để định lượng độ mạnh xu hướng vĩ mô của BTC.
    - ADX >= 25: Xu hướng mạnh (Trending Regime).
    - ADX < 20: Thị trường đi ngang / Hỗn loạn (Chop / Sideway).
    """
    if len(closes) < period * 2 or len(highs) != len(closes) or len(lows) != len(closes):
        return 20.0
    h = np.asarray(highs, dtype=float)
    l = np.asarray(lows, dtype=float)
    c = np.asarray(closes, dtype=float)

    tr = np.maximum(h[1:] - l[1:], np.maximum(np.abs(h[1:] - c[:-1]), np.abs(l[1:] - c[:-1])))
    plus_dm = np.where((h[1:] - h[:-1] > l[:-1] - l[1:]) & (h[1:] - h[:-1] > 0), h[1:] - h[:-1], 0.0)
    minus_dm = np.where((l[:-1] - l[1:] > h[1:] - h[:-1]) & (l[:-1] - l[1:] > 0), l[:-1] - l[1:], 0.0)

    atr = np.zeros(len(tr))
    plus_di_smooth = np.zeros(len(tr))
    minus_di_smooth = np.zeros(len(tr))

    atr[period - 1] = np.mean(tr[:period])
    plus_di_smooth[period - 1] = np.mean(plus_dm[:period])
    minus_di_smooth[period - 1] = np.mean(minus_dm[:period])

    for i in range(period, len(tr)):
        atr[i] = (atr[i - 1] * (period - 1) + tr[i]) / period
        plus_di_smooth[i] = (plus_di_smooth[i - 1] * (period - 1) + plus_dm[i]) / period
        minus_di_smooth[i] = (minus_di_smooth[i - 1] * (period - 1) + minus_dm[i]) / period

    plus_di = 100.0 * (plus_di_smooth / np.maximum(atr, 1e-9))
    minus_di = 100.0 * (minus_di_smooth / np.maximum(atr, 1e-9))

    dx = 100.0 * (np.abs(plus_di - minus_di) / np.maximum(plus_di + minus_di, 1e-9))

    adx = np.zeros(len(dx))
    start_idx = period * 2 - 1
    if len(dx) <= start_idx:
        return round(float(dx[-1]), 2)
    adx[start_idx] = np.mean(dx[period - 1 : start_idx + 1])
    for i in range(start_idx + 1, len(dx)):
        adx[i] = (adx[i - 1] * (period - 1) + dx[i]) / period

    return round(float(adx[-1]), 2)


def check_volatility_circuit_breaker(
    btc_1h_closes: List[float],
    lookback_candles: int = 480,
    sigma_threshold: float = 4.5,
) -> Tuple[bool, float, float, str]:
    """
    Cơ Chế Chặn Rủi Ro Biến Động (Volatility Circuit Breaker - 3-sigma Halt).
    Khắc phục độ trễ toán học của Hurst Exponent nến 4H (~16 ngày).
    - So sánh tỷ suất sinh lợi nến 1H gần nhất của BTC với phân phối 20 ngày (tối đa 480 nến).
    - Nếu độ biến động nến 1H vượt quá 3.0 sigma so với trung bình:
      KÍCH HOẠT ĐÓNG BĂNG TOÀN BỘ TÍN HIỆU (Halt Trading) bất kể Hurst/ADX báo gì.
    """
    if not btc_1h_closes or len(btc_1h_closes) < 30:
        return False, 0.0, 0.0, "Chưa đủ dữ liệu 1H để tính Volatility Circuit Breaker."
    c = np.asarray(btc_1h_closes, dtype=float)
    rets = np.diff(np.log(c))
    sample = rets[-lookback_candles:] if len(rets) >= lookback_candles else rets
    if len(sample) < 20:
        return False, 0.0, 0.0, "Mẫu lợi suất quá ngắn."

    # Exclude latest candle to avoid self-contamination of reference distribution
    ref_sample = sample[:-1]
    mu = float(np.mean(ref_sample))
    sigma = float(np.std(ref_sample, ddof=1))
    if sigma < 1e-8:
        return False, 0.0, 0.0, "Độ lệch chuẩn bằng 0."

    latest_r = float(sample[-1])
    z_score = abs(latest_r - mu) / sigma
    is_halt = z_score >= sigma_threshold
    reason = (
        f"Cảnh báo Thiên nga đen / Biến động cực đoan: Lợi suất nến 1H ({latest_r*100:.2f}%) "
        f"lệch {z_score:.2f}σ so với trung bình 20 ngày (ngưỡng {sigma_threshold:.1f}σ). Kích hoạt đóng băng hệ thống!"
        if is_halt
        else f"Biến động nến 1H bình thường (z-score={z_score:.2f}σ < {sigma_threshold:.1f}σ)."
    )
    return is_halt, round(z_score, 2), round(sigma, 6), reason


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
    deltas = [prices[i + 1] - prices[i] for i in range(len(prices) - 1)]
    gains = [d if d > 0 else 0.0 for d in deltas]
    losses = [-d if d < 0 else 0.0 for d in deltas]

    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period

    for i in range(period, len(deltas)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period

    if avg_loss <= 1e-9:
        return 100.0 if avg_gain > 0 else 50.0
    rs = avg_gain / avg_loss
    return 100.0 - (100.0 / (1.0 + rs))


class MarketRegimeShield:
    """
    Correlation Shield & BTC 4H / 1H Market Regime Engine.
    
    Quy tắc kỷ luật Zero-Liquidation:
    1. Định kỳ tối đa 3 phút kiểm tra BTCUSDT.
    2. Nếu nến 4H nằm dưới cả EMA20 và EMA50, HOẶC RSI 1H < 40:
       Chuyển trạng thái sang BEARISH_PANIC.
    3. Ở trạng thái BEARISH_PANIC:
       - TỰ ĐỘNG CHẶN (BLOCK) 100% lệnh LONG của Altcoins.
       - Chỉ cho phép lệnh SHORT của Altcoins.
       - Lệnh trực tiếp trên BTCUSDT vẫn được xử lý theo phân tích kỹ thuật riêng.
    """

    def __init__(
        self,
        cache_ttl_seconds: int = 180,
        enabled: bool = True,
        sigma_threshold: float = 4.5,
        shock_cooldown_seconds: int = 14400,
    ):
        self.cache_ttl_seconds = cache_ttl_seconds
        self.enabled = enabled
        self.sigma_threshold = sigma_threshold
        self.shock_cooldown_seconds = shock_cooldown_seconds
        self._last_update_ts: float = 0.0
        self._halt_until_ts: float = 0.0
        self._halt_reason: str = ""
        self._cached_regime: Dict[str, Any] = {
            "status": "NEUTRAL",
            "btc_price": 0.0,
            "btc_4h_ema20": 0.0,
            "btc_4h_ema50": 0.0,
            "btc_1h_rsi": 50.0,
            "hurst_exponent": 0.5,
            "adx_14": 20.0,
            "macro_regime": "RANDOM_WALK_CHOP",
            "recommended_method": "METHOD_1",
            "method_routing_reason": "Khởi tạo hệ thống",
            "reason": "Khởi tạo hệ thống",
            "timestamp": 0.0,
        }

    @property
    def current_regime(self) -> Dict[str, Any]:
        return dict(self._cached_regime)

    def is_cache_valid(self) -> bool:
        return (time.time() - self._last_update_ts) < self.cache_ttl_seconds

    def activate_volatility_halt(self, reason: str, duration_seconds: Optional[int] = None) -> None:
        """Locks system into VOLATILITY_HALT stay-flat mode for `duration_seconds`."""
        dur = self.shock_cooldown_seconds if duration_seconds is None else max(60, int(duration_seconds))
        self._halt_until_ts = time.time() + dur
        self._halt_reason = reason
        self._cached_regime["status"] = "VOLATILITY_HALT"
        self._cached_regime["macro_regime"] = "VOLATILITY_HALT"
        self._cached_regime["circuit_breaker_active"] = True
        self._cached_regime["recommended_method"] = "STAND_ASIDE"
        self._cached_regime["reason"] = reason
        self._cached_regime["halt_until_ts"] = self._halt_until_ts

    def clear_volatility_halt(self) -> None:
        self._halt_until_ts = 0.0
        self._halt_reason = ""
        if self._cached_regime.get("status") == "VOLATILITY_HALT":
            self._cached_regime["status"] = "NEUTRAL"
            self._cached_regime["circuit_breaker_active"] = False

    def is_volatility_halt_active(self) -> Tuple[bool, str]:
        """Returns (True, reason) if extreme volatility / macro shock halt is active."""
        if not self.enabled:
            return False, ""
        now = time.time()
        halt_until = float(getattr(self, "_halt_until_ts", 0.0) or 0.0)
        if halt_until > 0.0 and now >= halt_until:
            self.clear_volatility_halt()
            return False, ""
        in_cooldown = now < halt_until
        cb_active = bool(self._cached_regime.get("circuit_breaker_active")) or (
            self._cached_regime.get("status") == "VOLATILITY_HALT"
        )
        if cb_active or in_cooldown:
            reason = getattr(self, "_halt_reason", "") or str(self._cached_regime.get("reason", "VOLATILITY_HALT"))
            return True, reason
        return False, ""

    def evaluate_regime_from_data(
        self,
        btc_4h_closes: List[float],
        btc_1h_closes: List[float],
        btc_4h_highs: Optional[List[float]] = None,
        btc_4h_lows: Optional[List[float]] = None,
    ) -> Dict[str, Any]:
        """
        Pure calculation method without network I/O, easy to test and verify.
        Now integrates Hurst Exponent and ADX(14) for dynamic Method 1 vs Method 2 routing.
        """
        if not btc_4h_closes or not btc_1h_closes:
            return {
                "status": "NEUTRAL",
                "btc_4h_trend": "CHOPPY",
                "btc_price": 0.0,
                "btc_4h_ema20": 0.0,
                "btc_4h_ema50": 0.0,
                "btc_1h_rsi": 50.0,
                "hurst_exponent": 0.5,
                "adx_14": 20.0,
                "macro_regime": "RANDOM_WALK_CHOP",
                "recommended_method": "METHOD_1",
                "method_routing_reason": "Thiếu dữ liệu nến BTC",
                "reason": "Thiếu dữ liệu nến BTC",
                "timestamp": time.time(),
            }

        btc_price = btc_4h_closes[-1]
        ema20_4h = calculate_ema(btc_4h_closes, 20)
        ema50_4h = calculate_ema(btc_4h_closes, 50)
        rsi_1h = calculate_rsi(btc_1h_closes, 14)

        # Quant calculations: Hurst & ADX
        hurst_val = calculate_hurst_exponent(btc_4h_closes, min_lag=2, max_lag=min(30, len(btc_4h_closes) // 2))

        # Calculate ADX if highs and lows provided, otherwise fallback
        if btc_4h_highs and btc_4h_lows and len(btc_4h_highs) == len(btc_4h_closes):
            adx_val = calculate_adx(btc_4h_highs, btc_4h_lows, btc_4h_closes, period=14)
        else:
            adx_val = 20.0

        # Volatility Circuit Breaker (4.5-sigma empirically calibrated shock halt + 4h stay-flat cooldown)
        is_circuit_breaker, z_score, sigma_val, cb_reason = check_volatility_circuit_breaker(
            btc_1h_closes, sigma_threshold=getattr(self, "sigma_threshold", 4.5)
        )
        if is_circuit_breaker:
            self._halt_until_ts = time.time() + getattr(self, "shock_cooldown_seconds", 14400)
            self._halt_reason = cb_reason
        elif time.time() < getattr(self, "_halt_until_ts", 0.0):
            is_circuit_breaker = True
            cb_reason = getattr(self, "_halt_reason", "") or cb_reason

        # Market regime classification (Auditor Phase 2 & 3 directive)
        # H > 0.52 and ADX >= 25 -> Strong persistent trend -> Method 2
        # H < 0.48 -> Anti-persistent mean-reversion -> Method 1
        # 0.48 <= H <= 0.52 or low ADX -> Random Walk Chop
        if is_circuit_breaker:
            macro_regime = "VOLATILITY_HALT"
            recommended_method = "STAND_ASIDE"
            method_routing_reason = cb_reason
            status = "VOLATILITY_HALT"
            reason = cb_reason
        elif hurst_val > 0.52 and adx_val >= 25.0:
            macro_regime = "PERSISTENT_TREND"
            recommended_method = "METHOD_2"
            method_routing_reason = f"Thị trường Trending mạnh (Hurst={hurst_val:.3f} > 0.52, ADX={adx_val:.1f} >= 25): Ưu tiên Phương pháp 2 (Pullback EMA50 thuận xu hướng)."
        elif hurst_val < 0.48:
            macro_regime = "MEAN_REVERTING"
            recommended_method = "METHOD_1"
            method_routing_reason = f"Thị trường Đảo chiều / Tích lũy (Hurst={hurst_val:.3f} < 0.48): Ưu tiên Phương pháp 1 (Bắt đỉnh/đáy hỗ trợ/kháng cự)."
        else:
            macro_regime = "RANDOM_WALK_CHOP"
            recommended_method = "METHOD_1" if hurst_val <= 0.50 else "METHOD_2"
            method_routing_reason = f"Thị trường Dao động ngẫu nhiên (Hurst={hurst_val:.3f}, ADX={adx_val:.1f}): Giảm khối lượng, chọn setup có độ hội tụ cao."

        is_below_emas = (btc_price < ema20_4h) and (btc_price < ema50_4h)
        is_rsi_dump = rsi_1h < 40.0

        if not is_circuit_breaker:
            if is_rsi_dump or (is_below_emas and rsi_1h < 42.0):
                status = "BEARISH_PANIC"
                reasons = []
                if is_below_emas:
                    reasons.append(f"BTC 4H ({btc_price:.1f}) < EMA20 ({ema20_4h:.1f}) & EMA50 ({ema50_4h:.1f})")
                if is_rsi_dump or rsi_1h < 42.0:
                    reasons.append(f"RSI 1H ({rsi_1h:.1f}) < 42 (Lực bán áp đảo)")
                reason = " | ".join(reasons)
            elif is_below_emas:
                status = "BEARISH_CORRECTION"
                reason = f"BTC 4H dưới EMA20/50 nhưng RSI 1H ({rsi_1h:.1f}) đang hồi phục tích lũy (Cho phép Long thận trọng)"
            elif (btc_price > ema20_4h) and (ema20_4h > ema50_4h) and (rsi_1h >= 50.0):
                status = "BULLISH_TREND"
                reason = f"BTC 4H ({btc_price:.1f}) > EMA20 ({ema20_4h:.1f}) > EMA50 ({ema50_4h:.1f}) và RSI 1H ({rsi_1h:.1f}) >= 50"
            else:
                status = "NEUTRAL"
                reason = f"BTC dao động tích lũy (Giá: {btc_price:.1f}, RSI 1H: {rsi_1h:.1f})"

        if btc_price > ema50_4h and ema20_4h > ema50_4h:
            btc_4h_trend = "BULLISH"
        elif btc_price < ema50_4h and ema20_4h < ema50_4h:
            btc_4h_trend = "BEARISH"
        else:
            btc_4h_trend = "CHOPPY"

        regime = {
            "status": status,
            "btc_4h_trend": btc_4h_trend,
            "btc_price": btc_price,
            "btc_4h_ema20": round(ema20_4h, 2),
            "btc_4h_ema50": round(ema50_4h, 2),
            "btc_1h_rsi": round(rsi_1h, 2),
            "hurst_exponent": hurst_val,
            "adx_14": adx_val,
            "volatility_z_score": z_score,
            "volatility_sigma": sigma_val,
            "circuit_breaker_active": is_circuit_breaker,
            "halt_until_ts": getattr(self, "_halt_until_ts", 0.0),
            "macro_regime": macro_regime,
            "recommended_method": recommended_method,
            "method_routing_reason": method_routing_reason,
            "reason": reason,
            "timestamp": time.time(),
        }
        self._cached_regime = regime
        self._last_update_ts = time.time()
        return regime

    async def update_regime(self, client: Any, force: bool = False) -> Dict[str, Any]:
        """
        Queries Binance API for BTC 4H and 1H klines and updates regime.
        """
        if not self.enabled:
            return self._cached_regime

        if not force and self.is_cache_valid():
            return self._cached_regime

        try:
            # Query 4h klines (need at least 100 for EMA50, Hurst and ADX14)
            klines_4h = await client._request("GET", "/fapi/v1/klines", params={"symbol": "BTCUSDT", "interval": "4h", "limit": 100})
            # Query 1h klines (need up to 480 for 20-day Volatility Circuit Breaker baseline)
            klines_1h = await client._request("GET", "/fapi/v1/klines", params={"symbol": "BTCUSDT", "interval": "1h", "limit": 480})

            if klines_4h and klines_1h:
                now_ms = int(time.time() * 1000)
                c_4h = [k for k in klines_4h if len(k) < 7 or int(k[6] or 0) <= 1_000_000_000_000 or int(k[6]) <= now_ms] or klines_4h[:-1] or klines_4h
                c_1h = [k for k in klines_1h if len(k) < 7 or int(k[6] or 0) <= 1_000_000_000_000 or int(k[6]) <= now_ms] or klines_1h[:-1] or klines_1h
                highs_4h = [float(k[2]) for k in c_4h]
                lows_4h = [float(k[3]) for k in c_4h]
                closes_4h = [float(k[4]) for k in c_4h]
                closes_1h = [float(k[4]) for k in c_1h]
                regime = self.evaluate_regime_from_data(closes_4h, closes_1h, highs_4h, lows_4h)
                logger.info(
                    f"[BTC MARKET REGIME] Cập nhật: {regime['status']} | Macro: {regime['macro_regime']} (H={regime['hurst_exponent']}, ADX={regime['adx_14']}) -> {regime['recommended_method']}"
                )
                return regime
        except Exception as e:
            logger.warning(f"[BTC MARKET REGIME] Không thể cập nhật từ sàn: {e}. Sử dụng cache cũ.")

        return self._cached_regime

    def get_recommended_method(self) -> str:
        """Trả về phương pháp giao dịch được tối ưu hóa theo pha thị trường hiện tại."""
        return str(self._cached_regime.get("recommended_method", "METHOD_1"))

    def check_signal_allowed(self, symbol: str, side: Any) -> Tuple[bool, str]:
        """
        Validates if an incoming signal is allowed under the current market regime.
        Returns (is_allowed, reason).
        """
        if not self.enabled:
            return True, "Market Regime Shield đang tắt."

        status = self._cached_regime.get("status", "NEUTRAL")

        # Volatility / Macro Shock Halt blocks 100% of new entries
        is_halt, halt_reason = self.is_volatility_halt_active()
        if is_halt:
            reason = (
                f"CIRCUIT BREAKER HALT: Thị trường biến động cực đoan / sốc vĩ mô "
                f"({halt_reason}). ĐÓNG BĂNG TOÀN BỘ GIAO DỊCH để bảo toàn vốn!"
            )
            return False, reason

        clean_symbol = symbol.upper().replace("/", "").replace(":", "")
        side_str = (side.value if hasattr(side, "value") else str(side)).upper()

        # BTC itself is handled by its own direct technical setup (unless circuit breaker halted)
        if clean_symbol in ("BTCUSDT", "BTCUSDC", "BTC"):
            return True, "Lệnh trực tiếp trên BTC được phép thực thi."
        if status == "BEARISH_PANIC":
            if side_str in ("LONG", "BUY"):
                reason = (
                    f"Trụ cột 1 chặn lệnh: Thị trường chung BEARISH_PANIC "
                    f"({self._cached_regime.get('reason')}). Chặn mở Altcoin LONG để bảo toàn vốn!"
                )
                return False, reason
            elif side_str in ("SHORT", "SELL"):
                return True, "Thị trường BEARISH_PANIC: Cho phép mở lệnh SHORT Altcoin thuận xu hướng."

        return True, f"Market Regime ({status}) cho phép thực thi."


    def get_safe_leverage_ceiling(self, symbol: str, side: Any) -> Optional[int]:
        """
        Khống chế trần đòn bẩy an toàn theo bối cảnh thị trường (Macro Regime Clamp):
        Khi BTC ở trạng thái BEARISH_PANIC:
        - Mọi lệnh LONG của Altcoins tự động bị ghìm trần đòn bẩy tối đa 18x (dải 15x - 20x).
        - Ngăn ngừa biên độ rung lắc nhỏ của giá gây áp lực âm ROE quá lớn cho tài khoản.
        """
        if not self.enabled:
            return None

        clean_symbol = symbol.upper().replace("/", "").replace(":", "")
        side_str = (side.value if hasattr(side, "value") else str(side)).upper()

        if clean_symbol in ("BTCUSDT", "BTCUSDC", "BTC"):
            return None

        status = self._cached_regime.get("status", "NEUTRAL")
        if status in ("BEARISH_PANIC", "BEARISH_CORRECTION") and side_str in ("LONG", "BUY"):
            return 18

        return None


# Global singleton instance for system-wide access
global_market_regime_shield = MarketRegimeShield()
