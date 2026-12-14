import asyncio
import json
import logging
import os
import re
import sys
import time
import uuid
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Dict, List, Optional, Tuple

import aiohttp

from config.config import AppConfig
from core.enums import MarginMode, OrderSide, OrderType, PositionSide, SignalState
from core.models import SourceMetadata, ValidatedSignal
from services.quantum_ai_engine import (
    apply_cross_sectional_breadth,
    apply_cross_sectional_rs_ranks,
    apply_soft_oi_telemetry,
    calculate_rsi_series,
    calculate_stoch_rsi,
    calculate_bollinger_bands,
    compute_1d_bundle,
    compute_2h_bundle,
    compute_4h_bundle,
    compute_btc_vol_target_multiplier,
    detect_divergence,
    detect_liquidity_sweep,
    detect_order_block,
    fetch_funding_history_zscore,
    fetch_funding_rates_map,
    fetch_oi_24h_change_pct,
    filter_closed_klines,
)

logger = logging.getLogger("gemini_trader")
from services.gemini_key_rotator import GeminiKeyRotator

DEFAULT_WATCHLIST = [
    "AAVEUSDT", "ADAUSDT", "APTUSDT", "ARBUSDT", "ATOMUSDT", "AVAXUSDT",
    "BCHUSDT", "BNBUSDT", "BTCUSDT", "DOGEUSDT", "DOTUSDT", "ETCUSDT",
    "ETHUSDT", "FETUSDT", "FILUSDT", "INJUSDT", "LINKUSDT", "LTCUSDT",
    "NEARUSDT", "OPUSDT", "SOLUSDT", "SUIUSDT", "TRXUSDT", "UNIUSDT",
    "XMRUSDT", "XRPUSDT", "ZECUSDT",
]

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


class GeminiAutonomousTrader:
    """
    Autonomous AI & Quant Market Scanner:
    - Scans liquid Binance Futures pairs (K-lines 1h, EMA, RSI, ATR).
    - Queries Gemini 1.5/2.0 Flash with technical market snapshots for trade validation.
    - Built-in Quant Engine fallback if Gemini API key is missing or quota runs out.
    - Executes high-probability setups (>= 75% confidence, >= 2.0 R:R) with Zero-Liquidation risk.
    """

    in_flight_symbols: set[str] = set()

    def __init__(
        self,
        config: AppConfig,
        binance_client: Any,
        order_manager: Any = None,
        risk_engine: Any = None,
        signal_repo: Any = None,
        db: Any = None,
        entry_enabled_provider: Any = None,
        engine_status_provider: Any = None,
        reconciler_provider: Any = None,
    ):
        self.config = config
        self.client = binance_client
        self.order_manager = order_manager
        self.risk_engine = risk_engine
        if signal_repo is None and db is not None:
            from storage.database import SignalRepository
            signal_repo = SignalRepository(db)
        self.signal_repo = signal_repo
        self.db = db
        self._entry_enabled_provider = entry_enabled_provider
        self._engine_status_provider = engine_status_provider
        self._reconciler_provider = reconciler_provider

        # State
        ai_cfg = getattr(config, "ai", None)
        self.enabled: bool = getattr(ai_cfg, "enabled", False) if ai_cfg else getattr(config, "ai_trading_enabled", False)
        self.gemini_api_key: Optional[str] = (getattr(ai_cfg, "api_key", None) if ai_cfg else None) or os.getenv("GEMINI_API_KEY")
        self.scan_interval_minutes: int = getattr(ai_cfg, "scan_interval_minutes", 15) if ai_cfg else 15
        self.preferred_model: str = getattr(ai_cfg, "preferred_model", "gemini-3.5-flash") if ai_cfg else "gemini-3.5-flash"
        self.min_confidence: int = getattr(ai_cfg, "min_confidence", 80) if ai_cfg else 80
        self.watchlist: List[str] = list(getattr(ai_cfg, "watchlist", DEFAULT_WATCHLIST)) if ai_cfg else list(DEFAULT_WATCHLIST)
        self._top_watchlist_cache: List[str] = []
        self._top_watchlist_time: float = 0.0
        self._valid_symbol_cache: set[str] = set()
        self._valid_symbol_cache_time: float = 0.0
        self.last_scan_time: Optional[str] = None
        self.last_scan_results: List[Dict[str, Any]] = []
        self.last_scan_skipped_symbols: List[str] = []
        self.last_scan_symbol_validation_error: Optional[str] = None
        self._is_scanning: bool = False
        self._gemini_key_invalid: bool = False
        self.key_rotator = GeminiKeyRotator.get_instance()

        # Load persisted scan results cache if available to survive backend restarts
        try:
            cache_file = os.path.join(getattr(self.config, "data_dir", "./data"), "ai_last_scan.json")
            if os.path.exists(cache_file):
                with open(cache_file, "r", encoding="utf-8") as f_cache:
                    cached_data = json.load(f_cache)
                    self.last_scan_time = cached_data.get("scan_time")
                    self.last_scan_results = cached_data.get("setups", [])
                    logger.info(f"Loaded {len(self.last_scan_results)} cached AI setups from {cache_file}")
        except Exception as e_cache_init:
            logger.debug(f"Failed to load cached AI scan results: {e_cache_init}")

        from services.quantum_ai_engine import QuantumAIEngine
        from services.market_sentiment_news_guardian import MarketSentimentNewsGuardian
        from services.quantum_council_harness import QuantumCouncilArbiter
        self.quantum_engine = QuantumAIEngine(config, binance_client)
        self.sentiment_guardian = MarketSentimentNewsGuardian(config=self.config)
        self.council_arbiter = QuantumCouncilArbiter(
            config=self.config,
            binance_client=self.client,
            quantum_engine=self.quantum_engine,
            sentiment_guardian=self.sentiment_guardian,
        )
        self._api_cooldown_until: float = 0.0
        self._quota_status: str = "NORMAL"  # NORMAL | RATE_LIMITED_COOLDOWN | PREPAY_DEPLETED
        self._daily_api_calls: int = 0
        self._daily_calls_reset_date: str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        self._running_task: Optional[asyncio.Task] = None

        # V2.3 Market Cooldown Buffer & Trade Interval Tracking
        self.symbol_last_closed: Dict[str, float] = {}
        self.symbol_last_was_loss: Dict[str, bool] = {}
        self.last_trade_opened_at: float = self._get_last_trade_from_db()
        self._last_btc_klines_4h: Optional[List[Any]] = None
        self._last_btc_vol_mult: float = 1.0
        self._peak_equity: Decimal = Decimal("0")
        self._ai_msg_seq: int = 0
        self._donchian_attempted_bar_ms: Dict[str, int] = {}
        if hasattr(self, "council_arbiter") and self.council_arbiter:
            self.council_arbiter.last_trade_opened_at = self.last_trade_opened_at

    def _next_ai_msg_id(self) -> int:
        """Generates a strictly monotonic integer message_id to prevent SQLite UNIQUE collisions."""
        self._ai_msg_seq += 1
        return int(time.time() * 1000) * 100 + (self._ai_msg_seq % 100)

    def _get_smooth_dd_multiplier(self, current_equity: Decimal) -> Decimal:
        """
        Total-Equity Smooth Drawdown Throttle (6%..22% -> 1.0..0.45) with persisted peak_equity.
        """
        exec_cfg = getattr(self.config, "execution", None)
        if not bool(getattr(exec_cfg, "smooth_dd_throttle_enabled", False)) or current_equity <= Decimal("0"):
            return Decimal("1.0")
        peak = max(self._peak_equity, current_equity)
        if self.db and hasattr(self.db, "get_runtime_state"):
            try:
                saved = self.db.get_runtime_state("peak_equity")
                if saved:
                    peak = max(peak, Decimal(saved))
            except Exception:
                pass
        self._peak_equity = peak
        if self.db and hasattr(self.db, "set_runtime_state"):
            try:
                self.db.set_runtime_state("peak_equity", str(peak))
            except Exception:
                pass
        if peak <= Decimal("0"):
            return Decimal("1.0")
        dd = float((peak - current_equity) / peak)
        if dd <= 0.06:
            return Decimal("1.0")
        if dd >= 0.22:
            return Decimal("0.45")
        mult = 1.0 - ((dd - 0.06) / 0.16) * 0.55
        return Decimal(str(round(max(0.45, min(1.0, mult)), 4)))

    @staticmethod
    def _parse_utc_ts(raw_val: Any) -> float:
        """Parses SQLite naive UTC or timezone-aware ISO timestamps strictly as UTC epoch seconds."""
        if not raw_val:
            return 0.0
        text = str(raw_val).strip()
        if "T" not in text and " " in text:
            text = text.replace(" ", "T", 1)
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).timestamp()

    def _count_active_donchian_slots(self, active_syms: set) -> int:
        """Counts open positions / pending limits belonging to DONCHIAN_20_4H_BREAKOUT."""
        if not active_syms or not self.db:
            return 0
        try:
            with self.db.get_connection() as conn:
                rows = conn.execute(
                    """
                    SELECT s.signal_id, s.symbol
                    FROM signals s
                    WHERE s.state IN ('ENTRY_PENDING', 'PARTIALLY_FILLED', 'OPEN_PROTECTED', 'EXITING')
                    """
                ).fetchall()
                don_syms = set()
                for sig_id, sym in rows:
                    sym_u = str(sym or "").upper()
                    if sym_u not in active_syms or sym_u in don_syms:
                        continue
                    tl = conn.execute(
                        "SELECT description, payload_json FROM signal_timeline WHERE signal_id = ?",
                        (sig_id,),
                    ).fetchall()
                    if any(
                        "DONCHIAN" in str(d or "").upper() or "DONCHIAN" in str(p or "").upper()
                        for d, p in tl
                    ):
                        don_syms.add(sym_u)
                return len(don_syms)
        except Exception:
            return 0

    def _get_last_closed_info_from_db(self, symbol: str) -> Tuple[float, bool]:
        """Truy vấn thời điểm đóng vị thế và kết quả (lỗ/stop-loss hay không) từ Database."""
        if not self.db:
            return 0.0, False
        try:
            with self.db.get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute(
                    "SELECT updated_at, blocking_reason FROM signals WHERE symbol = ? AND state = 'CLOSED' ORDER BY updated_at DESC LIMIT 1",
                    (symbol,)
                )
                row = cursor.fetchone()
                if row and row[0]:
                    ts = self._parse_utc_ts(row[0])
                    reason = str(row[1] or "").upper()
                    was_loss = any(k in reason for k in ("STOP_LOSS", "SL", "LOSS", "EARLY", "CUT", "INVALIDATION"))
                    return ts, was_loss
        except Exception as e:
            logger.debug(f"Error querying last closed from DB for {symbol}: {e}")
        return 0.0, False

    def _get_last_closed_from_db(self, symbol: str) -> float:
        ts, _ = self._get_last_closed_info_from_db(symbol)
        return ts

    def _get_last_trade_from_db(self) -> float:
        """Truy vấn thời điểm mở lệnh gần nhất toàn hệ thống từ Database."""
        if not self.db:
            return 0.0
        try:
            with self.db.get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute(
                    "SELECT created_at FROM signals ORDER BY created_at DESC LIMIT 1"
                )
                row = cursor.fetchone()
                if row and row[0]:
                    return self._parse_utc_ts(row[0])
        except Exception as e:
            logger.debug(f"Error querying last trade from DB: {e}")
        return 0.0

    def record_position_closed(self, symbol: str, closed_at: Optional[float] = None, was_loss: bool = False) -> None:
        """Ghi nhận thời điểm đóng vị thế và kết quả cho coin X để kích hoạt Market Cooldown Buffer."""
        sym = symbol.upper().replace("/", "").replace(":", "")
        ts = closed_at or time.time()
        self.symbol_last_closed[sym] = ts
        self.symbol_last_was_loss[sym] = was_loss
        if hasattr(self, "council_arbiter") and self.council_arbiter:
            self.council_arbiter.record_position_closed(sym, ts)

    def record_trade_opened(self, symbol: str, opened_at: Optional[float] = None) -> None:
        """Ghi nhận thời điểm mở vị thế mới để kiểm soát Global Trade Interval 15m."""
        ts = opened_at or time.time()
        self.last_trade_opened_at = ts
        if hasattr(self, "council_arbiter") and self.council_arbiter:
            self.council_arbiter.record_trade_opened(symbol, ts)

    def get_symbol_cooldown_remaining(self, symbol: str) -> int:
        """
        Trả về số giây làm nguội còn lại của coin X:
        - Nếu vừa dính SL / Lỗ: 4 tiếng = 14400s (chống bẫy Revenge Trading).
        - Nếu đóng hòa vốn / lãi: 30 phút = 1800s.
        """
        sym = symbol.upper().replace("/", "").replace(":", "")
        last_closed = self.symbol_last_closed.get(sym, 0.0)
        was_loss = self.symbol_last_was_loss.get(sym, False)
        if last_closed <= 0.0 and self.db:
            last_closed, db_was_loss = self._get_last_closed_info_from_db(sym)
            if last_closed > 0.0:
                self.symbol_last_closed[sym] = last_closed
                self.symbol_last_was_loss[sym] = db_was_loss
                was_loss = db_was_loss
        req_cooldown = 14400 if was_loss else 1800
        elapsed = time.time() - last_closed
        if 0 <= elapsed < req_cooldown:
            return int(req_cooldown - elapsed)
        return 0

    def get_global_trade_interval_remaining(self) -> int:
        """Trả về số giây khoảng cách còn lại giữa 2 lần mở vị thế bất kỳ (15 phút = 900s)."""
        last_trade = self.last_trade_opened_at
        if last_trade <= 0.0 and self.db:
            last_trade = self._get_last_trade_from_db()
            if last_trade > 0.0:
                self.last_trade_opened_at = last_trade
        elapsed = time.time() - last_trade
        if 0 <= elapsed < 900:
            return int(900 - elapsed)
        return 0

    def get_cooldown_remaining(self) -> int:
        remaining = self._api_cooldown_until - time.time()
        return max(0, int(remaining))

    def _execution_gate_reason(self) -> Optional[str]:
        """Return reason when autonomous entry is not in a trusted lifecycle state."""
        from config.config import exchange_writes_enabled
        if not exchange_writes_enabled(self.config):
            return f"Exchange writes blocked in {self.config.mode.value} mode"
        if not callable(self._entry_enabled_provider) or not self._entry_enabled_provider():
            return "AI execution blocked while entry lifecycle is disabled"
        if callable(self._engine_status_provider):
            status = self._engine_status_provider()
            status_value = getattr(status, "value", str(status))
            if status_value not in {"RUNNING_LISTEN", "RUNNING_SHADOW", "RUNNING_AI"}:
                # If trading is enabled in LIVE mode, do not block AI execution on status naming desync
                if not (self.config.live_trading_enabled or getattr(self.config.mode, "value", "") == "LIVE"):
                    return f"AI execution requires active protected engine lifecycle (got {status_value})"

        # Daily Profit Target Cooldown: Prevent overtrading once daily profit target is locked
        if callable(getattr(self, "_reconciler_provider", None)):
            rec = self._reconciler_provider()
            if rec and hasattr(rec, "is_daily_profit_target_cooldown_active"):
                is_active, rem_s, cd_reason = rec.is_daily_profit_target_cooldown_active()
                if is_active:
                    return f"DAILY_PROFIT_TARGET_COOLDOWN: {cd_reason}"

        # Persistent database fallback check for daily target alert
        if self.db and hasattr(self.db, "get_connection"):
            try:
                from datetime import timedelta
                vn_today_str = datetime.now(timezone(timedelta(hours=7))).strftime("%Y-%m-%d")
                with self.db.get_connection() as conn:
                    row = conn.execute(
                        "SELECT timestamp, message FROM app_alerts WHERE title = '🎯 CHỈ TIÊU LÃI NGÀY HOÀN THÀNH' AND timestamp >= ? ORDER BY id DESC LIMIT 1",
                        (vn_today_str,),
                    ).fetchone()
                    if row:
                        alert_ts_str = row["timestamp"]
                        dt_alert = datetime.fromisoformat(alert_ts_str.replace("Z", "+00:00"))
                        now_utc = datetime.now(timezone.utc)
                        elapsed = (now_utc - dt_alert).total_seconds()
                        cooldown_hours = float(getattr(getattr(self.config, "risk", None), "daily_profit_cooldown_hours", 4.0))
                        cooldown_s = cooldown_hours * 3600.0
                        if 0 <= elapsed < cooldown_s:
                            hours_rem = (cooldown_s - elapsed) / 3600.0
                            return f"DAILY_PROFIT_TARGET_COOLDOWN: Chỉ tiêu lãi ngày đã hoàn thành. Hệ thống tạm nghỉ {hours_rem:.1f}h để bảo vệ két sắt."
            except Exception as e_cd:
                logger.debug(f"Daily profit target alert check: {e_cd}")

        # Statistical Edge Decay Stop (Rolling sample HAC check - Lead Quant Auditor directive)
        if hasattr(self, "risk_engine") and self.db and hasattr(self.db, "get_connection"):
            try:
                with self.db.get_connection() as conn:
                    pnl_rows = conn.execute(
                        "SELECT net_pnl FROM daily_pnl ORDER BY date_str DESC LIMIT 50"
                    ).fetchall()
                    if len(pnl_rows) >= 30:
                        daily_pnls = [float(r["net_pnl"]) for r in pnl_rows]
                        decay_eval = self.risk_engine.evaluate_statistical_edge_decay(daily_pnls, min_sample_size=30)
                        if decay_eval.get("is_decayed"):
                            return f"STATISTICAL_EDGE_DECAY: {decay_eval.get('reason')}"
            except Exception as e_decay:
                logger.debug(f"Statistical edge decay check: {e_decay}")

        return None

    def _setup_is_current(self, setup: Dict[str, Any]) -> bool:
        """Require match to a recent scan result; never execute arbitrary untrusted signals."""
        scan_time = self.last_scan_time
        if not scan_time or not self.last_scan_results:
            return False
        try:
            age = (datetime.now(timezone.utc) - datetime.fromisoformat(scan_time)).total_seconds()
        except (TypeError, ValueError):
            return False
        max_age = max(3600, int(getattr(getattr(self.config, "risk", None), "signal_max_age_seconds", 300)) * 12)
        if age < 0 or age > max_age:
            return False

        required_fields = ("symbol", "direction", "entry_price", "stop_loss", "take_profit_1", "take_profit_2", "take_profit_3")

        def _match_candidate(cand: Dict[str, Any]) -> bool:
            if str(cand.get("symbol", "")).upper() != str(setup.get("symbol", "")).upper():
                return False
            if str(cand.get("direction", "")).upper() != str(setup.get("direction", "")).upper():
                return False
            for f in ("entry_price", "stop_loss", "take_profit_1", "take_profit_2", "take_profit_3"):
                try:
                    c_val = Decimal(str(cand.get(f, 0)))
                    s_val = Decimal(str(setup.get(f, 0)))
                    ref = c_val if c_val > 0 else Decimal("1")
                    if abs(c_val - s_val) / ref > Decimal("0.01"):
                        return False
                except Exception:
                    if str(cand.get(f)) != str(setup.get(f)):
                        return False
            return True

        return any(_match_candidate(candidate) for candidate in self.last_scan_results)

    def is_promising_candidate(self, snapshot: Dict[str, Any]) -> bool:
        """
        CPU-based Pre-Filter (< 1ms execution):
        Dramatically saves Gemini API quota (by 85-90%) by only querying AI
        when the coin is near key technical inflection points.
        """
        rsi = snapshot.get("rsi_14", 50.0)
        p = snapshot.get("current_price", 0.0)
        ema50 = snapshot.get("ema50", 0.0)
        chg = abs(snapshot.get("change_24h_pct", 0.0))

        # Condition 1: RSI in oversold or overbought pullback zones
        if rsi <= 36.0 or rsi >= 64.0:
            return True

        # Condition 2: Price retesting EMA50 within 1.5% in an active trend
        if ema50 > 0 and abs(p - ema50) / ema50 <= 0.015:
            return True

        # Condition 2b: Trending 4H Pullback candidate near EMA20 / 4H EMA20 (0.35% - 2.6% extension)
        trend_4h = snapshot.get("trend_4h", "CHOPPY")
        ema20 = snapshot.get("ema20", 0.0)
        ema_4h_20 = snapshot.get("ema_4h_20", 0.0)
        if trend_4h in ("BULLISH", "BEARISH") and p > 0:
            for lvl in (ema20, ema_4h_20):
                if lvl > 0 and 0.0035 <= abs(p - lvl) / p <= 0.026:
                    return True

        # Condition 3: Significant 24h momentum breakout
        if chg >= 4.0:
            return True

        # Condition 4: SMC Liquidity Sweep or RSI Divergence or Bollinger Band Exhaustion
        sweep = snapshot.get("sweep", {})
        if sweep.get("bull_sweep") or sweep.get("bear_sweep"):
            return True
        div = snapshot.get("divergence", {})
        if div.get("bullish_divergence") or div.get("bearish_divergence"):
            return True
        pct_b = snapshot.get("pct_b", 0.5)
        if pct_b <= 0.18 or pct_b >= 0.82:
            return True

        return False

    async def _filter_valid_symbols(self, symbols: List[str]) -> Tuple[List[str], List[str]]:
        """Validate configured symbols once per hour before requesting klines."""
        normalized = list(dict.fromkeys(str(symbol).upper().strip() for symbol in symbols if str(symbol).strip()))
        self.last_scan_symbol_validation_error = None
        try:
            if not self._valid_symbol_cache or time.time() - self._valid_symbol_cache_time >= 3600:
                self._valid_symbol_cache = await self.client.get_exchange_symbols()
                self._valid_symbol_cache_time = time.time()
            valid = [symbol for symbol in normalized if symbol in self._valid_symbol_cache]
            skipped = [symbol for symbol in normalized if symbol not in self._valid_symbol_cache]
            for symbol in skipped:
                logger.warning("Skipping unavailable Binance Futures symbol: %s", symbol)
            return valid, skipped
        except Exception as exc:
            self.last_scan_symbol_validation_error = str(exc)
            logger.warning("Could not validate Binance Futures symbols; keeping configured symbols: %s", exc)
            return normalized, []

    def _effective_max_slots(self, equity: Optional[Decimal] = None) -> int:
        """
        Determines empirical optimal concurrent slots by capital tier unless explicitly overridden:
        - Explicit config.single_position_cap_enabled=True -> 1 slot
        - Ferrari Mode -> config.risk.max_active_signals (default 20)
        - Adaptive capital slots: < $150 -> 1 slot, $150..<$320 -> 3 slots, >= $320 -> 4 slots
        """
        is_ferrari = bool(getattr(self.config, "ferrari_mode_enabled", False))
        if is_ferrari:
            return int(getattr(getattr(self.config, "risk", None), "max_active_signals", 20))
        explicit_single = getattr(self.config, "single_position_cap_enabled", None)
        if explicit_single is True:
            return 1
        adaptive = bool(getattr(getattr(self.config, "execution", None), "adaptive_capital_slots_enabled", True))
        if adaptive and equity is not None and equity > Decimal("0"):
            if equity < Decimal("150"):
                return 1
            if equity < Decimal("320"):
                return 3
            return 4
        return min(int(getattr(getattr(self.config, "risk", None), "max_active_signals", 3)), 5)

    async def get_market_snapshot(self, symbol: str) -> Optional[Dict[str, Any]]:
        """
        Collects genuine multi-timeframe (1H + 2H + 4H + 1D) causal indicators for a symbol from Binance.
        Excludes forming/unclosed candles via close_time_ms to eliminate lookahead bias.
        """
        try:
            session = await self.client._get_session()
            url_1h = f"{self.client.base_url}/fapi/v1/klines?symbol={symbol}&interval=1h&limit=121"
            url_2h = f"{self.client.base_url}/fapi/v1/klines?symbol={symbol}&interval=2h&limit=100"
            url_4h = f"{self.client.base_url}/fapi/v1/klines?symbol={symbol}&interval=4h&limit=120"
            url_1d = f"{self.client.base_url}/fapi/v1/klines?symbol={symbol}&interval=1d&limit=220"

            async def _fetch_klines(url: str):
                try:
                    async with session.get(url, timeout=aiohttp.ClientTimeout(total=8.0)) as resp:
                        if resp.status == 200:
                            return await resp.json()
                except Exception:
                    return None
                return None

            klines, klines_2h, klines_4h, klines_1d = await asyncio.gather(
                _fetch_klines(url_1h), _fetch_klines(url_2h), _fetch_klines(url_4h), _fetch_klines(url_1d)
            )
            if str(symbol).upper() == "BTCUSDT" and klines_4h:
                self._last_btc_klines_4h = klines_4h

            if not klines or len(klines) < 35:
                return None

            # Drop the last unclosed (forming) candle for indicator purity
            completed_klines = filter_closed_klines(klines, fallback_drop_min=35)
            forming_kline = klines[-1]

            c_opens = [float(k[1]) for k in completed_klines]
            c_highs = [float(k[2]) for k in completed_klines]
            c_lows = [float(k[3]) for k in completed_klines]
            c_closes = [float(k[4]) for k in completed_klines]
            c_volumes = [float(k[5]) for k in completed_klines]

            # Current price can be observed from the live forming candle's latest close/mark
            current_p = float(forming_kline[4])

            # Pure causal indicators strictly on completed closed bars
            ema20 = calculate_ema(c_closes, 20)
            ema50 = calculate_ema(c_closes, 50)
            rsi = calculate_rsi(c_closes, 14)
            rsi_series = calculate_rsi_series(c_closes, 14)
            atr = calculate_atr(c_highs, c_lows, c_closes, 14)
            k_stoch, d_stoch = calculate_stoch_rsi(c_closes)
            mid_bb, upper_bb, lower_bb, pct_b = calculate_bollinger_bands(c_closes)
            div = detect_divergence(c_closes, rsi_series)
            sweep = detect_liquidity_sweep(c_highs, c_lows, c_closes, c_opens)
            ob = detect_order_block(c_opens, c_highs, c_lows, c_closes)

            # Genuine 2H/4H/1D trend, ATR(14), ADX(14), Efficiency Ratio, Donchian20, and RS returns
            bundle_4h = compute_4h_bundle(klines_4h, c_closes, c_highs, c_lows)
            bundle_2h = compute_2h_bundle(klines_2h)
            bundle_1d = compute_1d_bundle(klines_1d)
            ema_4h_20 = bundle_4h["ema_4h_20"]
            ema_4h_50 = bundle_4h["ema_4h_50"]
            trend_4h = bundle_4h["trend_4h"]

            # Trend calculation on causal metrics
            if current_p > ema20 > ema50:
                trend = "STRONG_BULLISH"
            elif current_p > ema20:
                trend = "BULLISH"
            elif current_p < ema20 < ema50:
                trend = "STRONG_BEARISH"
            elif current_p < ema20:
                trend = "BEARISH"
            else:
                trend = "SIDEWAYS"

            change_24h_pct = ((current_p - c_closes[-24]) / c_closes[-24] * 100.0) if len(c_closes) >= 24 else 0.0

            last_open = c_opens[-1]
            last_high = c_highs[-1]
            last_low = c_lows[-1]
            last_close = c_closes[-1]
            candle_range = last_high - last_low if last_high > last_low else 1e-6
            upper_wick = last_high - max(last_open, last_close)
            lower_wick = min(last_open, last_close) - last_low
            upper_wick_ratio = upper_wick / candle_range
            lower_wick_ratio = lower_wick / candle_range

            vol_ma20 = sum(c_volumes[-20:]) / 20 if len(c_volumes) >= 20 else c_volumes[-1]
            vol_ratio = c_volumes[-1] / vol_ma20 if vol_ma20 > 0 else 1.0

            tick_size = 0.0001
            try:
                filt = await self.client.get_symbol_filter(symbol)
                if filt and filt.tick_size:
                    tick_size = float(filt.tick_size)
            except Exception:
                pass

            return {
                "symbol": symbol,
                "current_price": current_p,
                "ema20": round(ema20, 6),
                "ema50": round(ema50, 6),
                "ema_4h_20": round(ema_4h_20, 6),
                "ema_4h_50": round(ema_4h_50, 6),
                "atr_4h": round(bundle_4h["atr_4h"], 6),
                "adx_4h": round(bundle_4h["adx_4h"], 2),
                "er_4h": round(bundle_4h["er_4h"], 4),
                "chop_4h": bundle_4h.get("chop_4h"),
                "trend_4h": trend_4h,
                "ret_7d_vol_adj": bundle_4h["ret_7d_vol_adj"],
                "ret_14d_vol_adj": bundle_4h["ret_14d_vol_adj"],
                "donchian_high_20": bundle_4h.get("donchian_high_20", 0.0),
                "donchian_low_20": bundle_4h.get("donchian_low_20", 0.0),
                "last_4h_close": bundle_4h.get("last_4h_close", 0.0),
                "prev_4h_close": bundle_4h.get("prev_4h_close", 0.0),
                "last_4h_close_ms": bundle_4h.get("last_4h_close_ms", 0),
                **bundle_2h,
                **bundle_1d,
                "rsi_14": round(rsi, 2),
                "rsi": round(rsi, 2),
                "atr_14": round(atr, 6),
                "atr": round(atr, 6),
                "trend": trend,
                "change_24h_pct": round(change_24h_pct, 2),
                "change_24h": round(change_24h_pct, 2),
                "vol_ratio": vol_ratio,
                "upper_wick_ratio": upper_wick_ratio,
                "lower_wick_ratio": lower_wick_ratio,
                "recent_high": max(c_highs[-24:]),
                "recent_low": min(c_lows[-24:]),
                "last_high": last_high,
                "last_low": last_low,
                "k_stoch": k_stoch,
                "d_stoch": d_stoch,
                "pct_b": pct_b,
                "lower_bb": lower_bb,
                "upper_bb": upper_bb,
                "divergence": div,
                "sweep": sweep,
                "order_block": ob,
                "tick_size": tick_size,
                "recent_candles": [
                    {"open": float(k[1]), "high": float(k[2]), "low": float(k[3]), "close": float(k[4])}
                    for k in completed_klines[-5:]
                ],
            }
        except Exception as e:
            logger.warning(f"Error fetching snapshot for {symbol}: {e}")
            return None

    async def analyze_with_gemini(self, snapshot: Dict[str, Any], api_key: str) -> Optional[Dict[str, Any]]:
        """
        Multi-Agent Committee Evaluation (inspired by TauricResearch/TradingAgents):
        - Technical Analyst: Evaluates trend structure, EMA20/50, RSI(14), and ATR(14).
        - Bull Researcher: Builds the strongest bullish case and upside catalysts.
        - Bear Researcher: Actively stress-tests against traps, resistance, and divergences.
        - Risk Management Guardian: Enforces minimum 2.0 R:R and capital preservation.
        - Head Trader: Synthesizes consensus. Approves ONLY when conviction is high (>= 75%).
        """
        effective_key = api_key or self.gemini_api_key or (self.key_rotator.get_next_key() if self.key_rotator else None)
        if not effective_key or time.time() < self._api_cooldown_until:
            return None

        # Reset daily counter if new day UTC
        today_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        if self._daily_calls_reset_date != today_utc:
            self._daily_api_calls = 0
            self._daily_calls_reset_date = today_utc

        prompt = f"""You are an institutional Multi-Agent Trading Committee (Technical Analyst, Bull Researcher, Bear Researcher, Risk Guardian, and Head Trader) operating on Binance USD-M Futures.
Analyze this multi-timeframe market snapshot for {snapshot['symbol']}:
- Current Price: {snapshot['current_price']}
- Trend: {snapshot['trend']}
- 4H Macro Trend: {snapshot.get('trend_4h', 'CHOPPY')} | BTC 4H Trend: {snapshot.get('btc_trend_4h', 'UNKNOWN')}
- 4H ADX(14): {snapshot.get('adx_4h', 'N/A')} | 14D RS Percentile: {snapshot.get('rs_rank_14d', 'N/A')} | Funding Rate: {snapshot.get('funding_rate', 'N/A')}
- EMA 20: {snapshot['ema20']}, EMA 50: {snapshot['ema50']}
- RSI (14): {snapshot['rsi_14']}
- ATR (14): {snapshot['atr_14']}
- 24h Change: {snapshot['change_24h_pct']}%
- Recent 5 Candles (OHLC): {json.dumps(snapshot['recent_candles'])}

Follow this strict Dialectical Committee Workflow:
1. BULL RESEARCHER: Identifies all positive bullish price action signals, support levels, and upward continuation factors.
2. BEAR RESEARCHER: Identifies all bearish headwinds, resistance walls, RSI exhaustion, or false breakout risks.
3. RISK GUARDIAN: Evaluates whether a valid trade exists with R:R >= 2.0 and structural Stop Loss between 1.5% and 5.5%. Reject over-crowded funding extremes. If conflicting or high risk, issue VETO.
4. HEAD TRADER: Synthesizes the debate. STRICT RULE: Must align with Asset 4H Trend AND BTC 4H Trend (never approve Altcoin LONG when BTC 4H is BEARISH/CHOPPY, or SHORT when BTC 4H is BULLISH/CHOPPY). Prefer Maker LIMIT pullback entries. Approves LONG/SHORT only if confidence >= 80% and Risk Guardian approves. Otherwise, reject trade.

5. NEWS & BLACK SWAN SENTINEL: Checks whether there are sudden adverse news, SEC actions, cliff token unlocks, or breaking negative headlines for {snapshot['symbol']}. If high risk or opposing news shock, reject setup or set risk_verdict to VETOED.

Respond with ONLY valid JSON strictly matching this schema:
{{
    "has_setup": true or false,
    "direction": "LONG" or "SHORT",
    "confidence": integer strictly one of [80, 85, 90],
    "bull_arguments": "Vietnamese 1-sentence summary of the strongest Bull argument",
    "bear_arguments": "Vietnamese 1-sentence summary of the key Bear risk/counter-argument",
    "news_sentiment": "POSITIVE" or "NEUTRAL" or "NEGATIVE_RISK",
    "news_assessment": "Vietnamese short assessment of news/catalyst landscape",
    "risk_verdict": "APPROVED" or "VETOED",
    "rationale": "Vietnamese concise synthesis explaining the entry thesis and level invalidation",
    "entry_price": float (optimal Maker pullback entry price near EMA confluence),
    "stop_loss": float (structural invalidation level),
    "take_profit_1": float (1.6R target so 35% profit + fees lock before moving SL to breakeven),
    "take_profit_2": float (trend target 2.8R),
    "take_profit_3": float (4.5R runner)
}}
If no trade meets >= 80% confidence and R:R >= 2.0, set "has_setup": false and explain reason in "rationale"."""

        # Ultra-reliable free-tier & high-throughput models (verified 100% on active pool)
        available_models = [
            "gemini-3.5-flash-lite",
            "gemini-flash-lite-latest",
            "gemini-3.1-flash-lite",
            "gemini-3.5-flash",
            "gemini-3.8-flash",
        ]
        pref = getattr(self, "preferred_model", "gemini-3.5-flash-lite")
        # If user picked Argon on Free Tier (limit: 0), fallback to flash-lite seamlessly
        if pref == "gemini-4-argon" or pref not in available_models:
            pref = "gemini-3.5-flash-lite"

        models_to_try = [pref] + [m for m in available_models if m != pref]

        payload = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"response_mime_type": "application/json"},
        }

        max_key_attempts = min(5, max(1, len(self.key_rotator.slots)))
        try:
            session = await self.client._get_session()
            for _ in range(max_key_attempts):
                active_key = self.key_rotator.get_next_key() or api_key
                if not active_key:
                    break

                key_failed = False
                for model_name in models_to_try:
                    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={active_key}"
                    try:
                        async with session.post(url, json=payload, timeout=aiohttp.ClientTimeout(total=8.0)) as resp:
                            if resp.status == 200:
                                data = await resp.json()
                                candidates = data.get("candidates", [])
                                if candidates:
                                    text = candidates[0].get("content", {}).get("parts", [{}])[0].get("text", "")
                                    clean_text = text.strip()
                                    if clean_text.startswith("```json"):
                                        clean_text = clean_text[7:]
                                    elif clean_text.startswith("```"):
                                        clean_text = clean_text[3:]
                                    if clean_text.endswith("```"):
                                        clean_text = clean_text[:-3]
                                    clean_text = clean_text.strip()
                                    parsed = json.loads(clean_text)
                                    self._quota_status = "NORMAL"
                                    self._daily_api_calls += 1
                                    self.key_rotator.mark_success(active_key)
                                    if parsed.get("has_setup") and parsed.get("risk_verdict") != "VETOED":
                                        parsed["symbol"] = snapshot["symbol"]
                                        parsed["source"] = f"Gemini ({model_name})"
                                        return parsed
                                    return parsed
                            elif resp.status in (429, 404, 402, 400):
                                err_txt = await resp.text()
                                if "API key not valid" in err_txt or resp.status == 400:
                                    self.key_rotator.mark_invalid(active_key, err_txt)
                                    key_failed = True
                                    break
                                if resp.status == 429:
                                    logger.debug(f"[AITrader] Model {model_name} returned 429 on key {active_key[:6]}..., trying next model...")
                                    continue
                                if resp.status == 402 or "prepay" in err_txt.lower():
                                    self.key_rotator.mark_depleted(active_key, err_txt)
                                    key_failed = True
                                    break
                                if resp.status == 404:
                                    continue
                    except Exception as e_mod:
                        logger.warning(f"Error querying {model_name} with key {active_key[:6]}...: {e_mod}")
                        continue

                if key_failed:
                    continue
                # If we tried all models on this key and none succeeded, rotate to next key
                self.key_rotator.mark_rate_limited(active_key, cooldown_seconds=60.0, error_msg="All models exhausted quota on this key")
                continue
        except Exception as e:
            logger.warning(f"Gemini analysis error for {snapshot['symbol']}: {e}")

        return None

    def analyze_with_quant_rules(self, snapshot: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Quantum Cross-Sectional & Maker-Pullback Engine + Guarded Fallback."""
        # Priority 1: Evaluate empirically verified Quantum / Hybrid RS Limit Pullback archetypes
        if hasattr(self, "quantum_engine") and self.quantum_engine:
            quantum_setup = self.quantum_engine.evaluate_admin_archetypes(snapshot)
            if quantum_setup and quantum_setup.get("has_setup"):
                return quantum_setup

        # Legacy 1H Market Fallback (opt-in only; disabled by default to avoid negative-EV taker chasing)
        enable_legacy = bool(getattr(getattr(self.config, "execution", None), "enable_legacy_breakout_chasers", False))
        if not enable_legacy:
            return None

        p = snapshot["current_price"]
        ema20 = snapshot["ema20"]
        ema50 = snapshot["ema50"]
        rsi = snapshot["rsi_14"]
        atr = snapshot["atr_14"]
        sym = snapshot["symbol"]
        trend_4h = snapshot.get("trend_4h", "CHOPPY")

        if atr <= 0 or p <= 0:
            return None

        # Setup A: Bullish Trend Pullback (Price > EMA50, RSI pulled back to 38-48 range)
        if p > ema50 and 38.0 <= rsi <= 50.0 and ema20 >= ema50:
            if trend_4h == "BEARISH":
                return None
            sl_dist = max(atr * 1.3, p * 0.018)
            sl = p - sl_dist
            tp1 = p + (sl_dist * 1.60)
            tp2 = p + (sl_dist * 2.60)
            tp3 = p + (sl_dist * 4.00)
            return {
                "has_setup": True,
                "symbol": sym,
                "direction": "LONG",
                "archetype": "TREND_CONTINUATION",
                "confidence": 90,
                "bull_arguments": f"Giá duy trì vững chắc trên đường xu hướng EMA 50 ({ema50}), phe mua kiểm soát cấu trúc tăng.",
                "bear_arguments": "Cần thận trọng nếu RSI suy giảm xuyên thủng mốc 35 hoặc thủng đáy gần nhất.",
                "risk_verdict": "APPROVED",
                "rationale": f"Hồi quy xu hướng Tăng khung 1h: Giá giữ vững trên EMA 50 ({ema50}), RSI ({rsi}) về vùng tích lũy xung lực đẹp.",
                "entry_price": p,
                "stop_loss": round(sl, 6),
                "take_profit_1": round(tp1, 6),
                "take_profit_2": round(tp2, 6),
                "take_profit_3": round(tp3, 6),
                "source": "Quant Engine Fallback",
            }

        # Setup B: Bearish Trend Pullback (Price < EMA50, RSI bounced to 50-62 range)
        if p < ema50 and 50.0 <= rsi <= 62.0 and ema20 <= ema50:
            if trend_4h == "BULLISH":
                return None
            sl_dist = max(atr * 1.3, p * 0.018)
            sl = p + sl_dist
            tp1 = p - (sl_dist * 1.60)
            tp2 = p - (sl_dist * 2.60)
            tp3 = p - (sl_dist * 4.00)
            return {
                "has_setup": True,
                "symbol": sym,
                "direction": "SHORT",
                "archetype": "TREND_CONTINUATION",
                "confidence": 90,
                "bull_arguments": "Phe mua có nhịp hồi phục kỹ thuật nhẹ nhưng khối lượng không đột biến.",
                "bear_arguments": f"Cản động EMA 50 ({ema50}) đè nặng lên giá, RSI ({rsi}) suy kiệt xung lực hồi phục.",
                "risk_verdict": "APPROVED",
                "rationale": f"Hồi quy xu hướng Giảm khung 1h: Giá bị cản dưới EMA 50 ({ema50}), RSI ({rsi}) suy kiệt đà hồi phục.",
                "entry_price": p,
                "stop_loss": round(sl, 6),
                "take_profit_1": round(tp1, 6),
                "take_profit_2": round(tp2, 6),
                "take_profit_3": round(tp3, 6),
                "source": "Quant Engine Fallback",
            }

        # Setup C & D (Blind RSI Mean Reversion) have been deprecated:
        # Bắt dao rơi RSI đơn thuần bị loại bỏ hoàn toàn để bảo vệ 100% kỷ luật bảo toàn vốn.
        return None

    EXCLUDE_SYMBOLS = {
        "USDCUSDT", "FDUSDUSDT", "BUSDUSDT", "TUSDUSDT", "EURUSDT", "AEURUSDT"
    }

    async def get_top_liquid_watchlist(self, limit: int = 25) -> List[str]:
        """
        Dynamically retrieves Top 25 liquid USDT-M perpetual contracts from Binance.
        Caches results for 1 hour to prevent redundant ticker requests.
        """
        if self._top_watchlist_cache and (time.time() - self._top_watchlist_time < 3600):
            return self._top_watchlist_cache[:limit]

        try:
            session = await self.client._get_session()
            # Fetch active perpetual crypto symbols from exchangeInfo
            ex_url = f"{self.client.base_url}/fapi/v1/exchangeInfo"
            active_perps = set()
            async with session.get(ex_url, timeout=aiohttp.ClientTimeout(total=8.0)) as ex_resp:
                if ex_resp.status == 200:
                    ex_data = await ex_resp.json()
                    active_perps = {
                        s["symbol"] for s in ex_data.get("symbols", [])
                        if s.get("contractType") == "PERPETUAL"
                        and s.get("status") == "TRADING"
                        and s.get("quoteAsset") == "USDT"
                    }
                    if active_perps:
                        self._valid_symbol_cache = active_perps
                        self._valid_symbol_cache_time = time.time()

            url = f"{self.client.base_url}/fapi/v1/ticker/24hr"
            async with session.get(url, timeout=aiohttp.ClientTimeout(total=8.0)) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    usdt_pairs = [
                        d for d in data
                        if isinstance(d, dict)
                        and (not active_perps or d.get("symbol") in active_perps)
                        and d.get("symbol", "").endswith("USDT")
                        and d.get("symbol") not in self.EXCLUDE_SYMBOLS
                        and float(d.get("quoteVolume", 0) or 0) >= 30000000  # QUANTSMART Liquidity Gate: Min $30M 24h volume to eliminate thin-orderbook slippage
                    ]
                    usdt_pairs.sort(key=lambda x: float(x.get("quoteVolume", 0) or 0), reverse=True)
                    top_symbols = [d["symbol"] for d in usdt_pairs[:max(limit, 100)]]
                    if top_symbols:
                        self._top_watchlist_cache = top_symbols
                        self._top_watchlist_time = time.time()
                        logger.info(f"Updated dynamic Top {len(top_symbols)} liquid futures watchlist.")
                        return top_symbols[:limit]
        except Exception as e:
            logger.warning(f"Failed to fetch dynamic top watchlist: {e}")

        return self._top_watchlist_cache or self.watchlist or DEFAULT_WATCHLIST

    async def scan_market(self, symbols: Optional[List[str]] = None) -> List[Dict[str, Any]]:
        """
        Scans Top 100 liquid pairs and ranks potential trade setups.
        Uses 2-phase pipeline:
        Phase 1: Local CPU Technical Pre-Filter on all 100 coins (< 5 seconds total).
        Phase 2: Ranks promising candidates and queries Gemini 3.6+/Argon 4 on Top 3 highest-potential setups.
        Phase 3: Quantitative Engine fallback for remaining setups or cooldown periods.
        """
        if getattr(self, "_is_scanning", False):
            return self.last_scan_results or []
        self._is_scanning = True
        try:
            return await self._scan_market_internal(symbols)
        finally:
            self._is_scanning = False

    async def _scan_market_internal(self, symbols: Optional[List[str]] = None) -> List[Dict[str, Any]]:
        if symbols:
            target_symbols = symbols
        elif self.watchlist:
            target_symbols = self.watchlist
        else:
            target_symbols = await self.get_top_liquid_watchlist(limit=25)
        target_symbols, skipped_symbols = await self._filter_valid_symbols(target_symbols)

        setups: List[Dict[str, Any]] = []
        now_str = datetime.now(timezone.utc).isoformat()
        self.last_scan_time = now_str

        # Shock & Macro News Defense ("nằm im" when >= 4.5-sigma shock or emergency crisis news)
        try:
            from risk.market_regime_shield import global_market_regime_shield
            is_halt, halt_reason = global_market_regime_shield.is_volatility_halt_active()
            if is_halt:
                logger.warning(f"[SHOCK HALT] Hệ thống đang nằm im tránh bão ({halt_reason}). Bỏ qua quét kèo mới.")
                self.last_scan_results = []
                return []
            if not os.environ.get("PYTEST_CURRENT_TEST") or getattr(self.sentiment_guardian, "_test_force_macro_check", False):
                macro_halt, macro_reason = await self.sentiment_guardian.assess_emergency_macro_halt()
                if macro_halt:
                    global_market_regime_shield.activate_volatility_halt(macro_reason, duration_seconds=7200)
                    logger.warning(f"[MACRO_SHOCK_HALT] {macro_reason}. Tự động nằm im 2 giờ!")
                    try:
                        from telegram.dedicated_bot import get_dedicated_bot
                        bot = get_dedicated_bot()
                        if bot and bot.is_configured:
                            asyncio.create_task(bot.notify_news_shield_event("MACRO_SHOCK_HALT", macro_reason))
                    except Exception:
                        pass
                    self.last_scan_results = []
                    return []

                exec_cfg_guard = getattr(self.config, "execution", None)
                if bool(getattr(exec_cfg_guard, "macro_event_guard_enabled", True)):
                    pre_m = int(getattr(exec_cfg_guard, "macro_event_pre_minutes", 20) or 20)
                    post_m = int(getattr(exec_cfg_guard, "macro_event_post_minutes", 15) or 15)
                    ev_blocked, ev_reason, _ = await self.sentiment_guardian.check_macro_event_blackout(
                        pre_minutes=pre_m,
                        post_minutes=post_m,
                    )
                    if ev_blocked:
                        logger.warning(f"[MACRO_EVENT_GUARD] {ev_reason}. Tạm ngừng mở lệnh mới quanh giờ ra tin (giữ nguyên SL vị thế đang mở).")
                        try:
                            from telegram.dedicated_bot import get_dedicated_bot
                            bot = get_dedicated_bot()
                            if bot and bot.is_configured:
                                asyncio.create_task(bot.notify_news_shield_event("MACRO_EVENT_GUARD", ev_reason))
                        except Exception:
                            pass
                        self.last_scan_results = []
                        return []
        except Exception as e_halt:
            logger.debug(f"Shock halt pre-check notice: {e_halt}")

        # Phase 1: Collect Universe Snapshots + Batch Funding + 24h Volume + BTC Macro Context
        funding_map = await fetch_funding_rates_map(self.client)
        vol_map: Dict[str, float] = {}
        try:
            tickers = await self.client._request("GET", "/fapi/v1/ticker/24hr")
            if isinstance(tickers, list):
                vol_map = {
                    str(t.get("symbol", "")).upper(): float(t.get("quoteVolume", 0.0) or 0.0)
                    for t in tickers
                    if isinstance(t, dict) and t.get("symbol")
                }
        except Exception:
            pass

        all_snapshots: List[Dict[str, Any]] = []
        btc_snap: Optional[Dict[str, Any]] = None
        btc_trend_4h: Optional[str] = None

        for sym in target_symbols:
            snapshot = await self.get_market_snapshot(sym)
            if not snapshot:
                continue
            snapshot["quote_volume_24h"] = vol_map.get(sym, 0.0)
            if sym == "BTCUSDT":
                btc_snap = snapshot
                btc_trend_4h = snapshot.get("trend_4h")
            if sym in funding_map:
                snapshot["funding_rate"] = funding_map[sym]
            all_snapshots.append(snapshot)
            await asyncio.sleep(0.03)  # Gentle 30ms pacing for exchange weight safety

        if btc_snap is None and all_snapshots:
            btc_snap = await self.get_market_snapshot("BTCUSDT")
            if btc_snap:
                btc_trend_4h = btc_snap.get("trend_4h")

        apply_cross_sectional_rs_ranks(all_snapshots)
        apply_cross_sectional_breadth(all_snapshots)

        exec_cfg = getattr(self.config, "execution", None)
        self._last_btc_vol_mult = compute_btc_vol_target_multiplier(
            self._last_btc_klines_4h,
            min_mult=float(getattr(exec_cfg, "vol_target_min_mult", 0.65) or 0.65),
            max_mult=float(getattr(exec_cfg, "vol_target_max_mult", 1.25) or 1.25),
        )

        champ_mode = bool(
            getattr(exec_cfg, "hybrid_use_2h_trigger", False)
            or getattr(exec_cfg, "donchian_breakout_enabled", False)
        )

        promising_candidates: List[Tuple[float, Dict[str, Any]]] = []
        for snapshot in all_snapshots:
            if btc_trend_4h is not None:
                snapshot["btc_trend_4h"] = btc_trend_4h
            if btc_snap and btc_snap.get("close_1d") and btc_snap.get("ema_1d_200"):
                snapshot["btc_close_1d"] = btc_snap["close_1d"]
                snapshot["btc_ema_1d_200"] = btc_snap["ema_1d_200"]
            if btc_snap and btc_snap.get("ema_1d_50"):
                snapshot["btc_ema_1d_50"] = btc_snap["ema_1d_50"]
            if champ_mode or self.is_promising_candidate(snapshot):
                if snapshot.get("funding_rate") is not None and snapshot.get("funding_z") is None:
                    snapshot["funding_z"] = await fetch_funding_history_zscore(
                        self.client, snapshot["symbol"], snapshot["funding_rate"]
                    )
                rsi = snapshot.get("rsi_14", 50.0)
                chg = abs(snapshot.get("change_24h_pct", 0.0))
                rs14 = snapshot.get("rs_rank_14d")
                rs_bonus = 0.0
                if rs14 is not None:
                    rs_bonus = (float(rs14) if snapshot.get("trend_4h") == "BULLISH" else (1.0 - float(rs14))) * 30.0
                score = rs_bonus + abs(rsi - 50.0) * 1.2 + chg
                promising_candidates.append((score, snapshot))

        # Sort promising candidates by RS + inflection score descending
        promising_candidates.sort(key=lambda x: x[0], reverse=True)

        can_query_gemini = (
            self.key_rotator.has_healthy_keys()
            or (bool(self.gemini_api_key) and not self._gemini_key_invalid and time.time() > self._api_cooldown_until)
        )

        quant_covered_symbols = set()
        # Priority CHAMP_3SL_CLEAN: Evaluate deterministic quant Pullback + Donchian20 across full RS universe first
        soft_oi_enabled = bool(getattr(exec_cfg, "soft_oi_bonus_enabled", False))
        if champ_mode:
            for _, snap in promising_candidates:
                q_setup = self.analyze_with_quant_rules(snap)
                if q_setup and q_setup.get("has_setup"):
                    if q_setup.get("archetype") == "DONCHIAN_20_4H_BREAKOUT":
                        bar_ms = int(q_setup.get("last_4h_close_ms", 0) or 0)
                        if bar_ms > 0 and self._donchian_attempted_bar_ms.get(snap["symbol"]) == bar_ms:
                            continue
                    if soft_oi_enabled and "oi_24h_pct" not in q_setup:
                        oi_24h = await fetch_oi_24h_change_pct(self.client, q_setup["symbol"])
                        apply_soft_oi_telemetry(q_setup, oi_24h, enabled=True)
                    entry = q_setup.get("entry_price", 0)
                    sl = q_setup.get("stop_loss", 0)
                    tp2 = q_setup.get("take_profit_2", 0)
                    risk = abs(entry - sl)
                    reward = abs(tp2 - entry)
                    rr = round(reward / risk, 2) if risk > 0 else 0.0
                    q_setup["estimated_rr"] = rr
                    q_setup["vol_target_mult"] = self._last_btc_vol_mult
                    q_setup["atr_pct"] = (float(snap.get("atr_14", 0.0) or 0.0) / max(1e-9, float(snap.get("current_price", 1.0)))) * 100.0
                    if rr >= 1.8 and q_setup.get("confidence", 0) >= self.min_confidence:
                        setups.append(q_setup)
                        quant_covered_symbols.add(snap["symbol"])

        gemini_analyzed_symbols = set()
        if not champ_mode:
            # Phase 2 (Legacy / Non-CHAMP mode only): Send top 3 remaining candidates to Gemini
            if can_query_gemini and promising_candidates:
                top_for_ai = [(sc, sn) for sc, sn in promising_candidates if sn["symbol"] not in quant_covered_symbols][:3]
                for _, snap in top_for_ai:
                    await asyncio.sleep(2.5)  # 2.5s anti-burst throttle
                    ai_setup = await self.analyze_with_gemini(snap, self.gemini_api_key)
                    if ai_setup and ai_setup.get("has_setup"):
                        entry = ai_setup.get("entry_price", 0)
                        sl = ai_setup.get("stop_loss", 0)
                        tp2 = ai_setup.get("take_profit_2", 0)
                        risk = abs(entry - sl)
                        reward = abs(tp2 - entry)
                        rr = round(reward / risk, 2) if risk > 0 else 0.0
                        ai_setup["estimated_rr"] = rr
                        ai_setup["vol_target_mult"] = self._last_btc_vol_mult
                        ai_setup["quote_volume_24h"] = float(snap.get("quote_volume_24h", 0.0) or 0.0)
                        if rr >= 1.8 and ai_setup.get("confidence", 0) >= self.min_confidence:
                            gemini_analyzed_symbols.add(snap["symbol"])
                            setups.append(ai_setup)

            # Phase 3: Evaluate remaining promising candidates with Quant Engine Fallback
            for _, snap in promising_candidates:
                if snap["symbol"] in gemini_analyzed_symbols or snap["symbol"] in quant_covered_symbols:
                    continue
                q_setup = self.analyze_with_quant_rules(snap)
                if q_setup and q_setup.get("has_setup"):
                    entry = q_setup.get("entry_price", 0)
                    sl = q_setup.get("stop_loss", 0)
                    tp2 = q_setup.get("take_profit_2", 0)
                    risk = abs(entry - sl)
                    reward = abs(tp2 - entry)
                    rr = round(reward / risk, 2) if risk > 0 else 0.0
                    q_setup["estimated_rr"] = rr
                    q_setup["vol_target_mult"] = self._last_btc_vol_mult
                    q_setup["atr_pct"] = (float(snap.get("atr_14", 0.0) or 0.0) / max(1e-9, float(snap.get("current_price", 1.0)))) * 100.0
                    if rr >= 1.8 and q_setup.get("confidence", 0) >= self.min_confidence:
                        setups.append(q_setup)

        # Phase 4: Quantum Council Deliberation (Adversarial Multi-Agent Review)
        current_positions = []
        pending_entry_symbols = set()
        if self.client:
            try:
                current_positions = await self.client.get_open_positions()
            except Exception as e_pos:
                logger.debug(f"Unable to fetch positions for council deliberation: {e_pos}")
            try:
                all_open = await self.client.get_open_orders()
                pending_entry_symbols = {
                    str(o.get("symbol", "")).upper()
                    for o in (all_open or [])
                    if not o.get("reduceOnly") and o.get("type") == "LIMIT" and o.get("symbol")
                }
            except Exception:
                pass

        open_pos_syms = {
            str(p.get("symbol", "")).upper()
            for p in current_positions
            if abs(float(p.get("positionAmt", 0.0))) > 1e-8 and p.get("symbol")
        }
        active_pos_count = len(open_pos_syms | pending_entry_symbols)
        eq_dec: Optional[Decimal] = None
        if self.client and hasattr(self.client, "get_account_equity"):
            try:
                eq_val = await self.client.get_account_equity()
                eq_dec = Decimal(str(eq_val))
            except Exception:
                eq_dec = None
        slot_cap = self._effective_max_slots(eq_dec)
        if active_pos_count >= slot_cap:
            logger.info(
                f"[CAPITAL_SLOT_CAP] Đang có {active_pos_count}/{slot_cap} vị thế mở trên sàn. Tạm hoãn mở thêm kèo mới để tối ưu hóa biên lợi nhuận & bảo toàn ký quỹ."
            )
            return []

        snap_by_sym = {sn.get("symbol", ""): sn for sn in all_snapshots if isinstance(sn, dict) and sn.get("symbol")}
        active_syms_all = open_pos_syms | pending_entry_symbols
        active_don_slots = self._count_active_donchian_slots(active_syms_all)
        max_don_slots = int(getattr(exec_cfg, "donchian_max_slots", 2) or 2)
        queued_don_slots = 0

        validated_setups: List[Dict[str, Any]] = []
        for s in setups:
            sym = s.get("symbol", "")
            is_don_setup = s.get("archetype") == "DONCHIAN_20_4H_BREAKOUT"
            if is_don_setup and (active_don_slots + queued_don_slots) >= max_don_slots:
                logger.info(
                    f"[DONCHIAN_CAP_SKIP] Bỏ qua {sym} vì đã đạt trần Donchian ({active_don_slots + queued_don_slots}/{max_don_slots})"
                )
                skipped_symbols.append(sym)
                continue

            # Check per-symbol cooldown (Anti-Revenge Trading Buffer 30m / 4h after SL)
            cd_rem = self.get_symbol_cooldown_remaining(sym)
            if cd_rem > 0:
                logger.info(f"[COOLDOWN SKIP] Bỏ qua {sym} vì đang trong thời gian làm nguội ({cd_rem}s còn lại)")
                skipped_symbols.append(sym)
                continue

            is_champ_quant = s.get("archetype") in ("HYBRID_EMA_LIMIT_PULLBACK", "DONCHIAN_20_4H_BREAKOUT")
            try:
                council_ctx = dict(snap_by_sym.get(sym, {}))
                council_ctx.update(s)
                council_ctx["open_positions"] = current_positions
                council_ctx["last_closed_at"] = self.symbol_last_closed.get(sym) or self._get_last_closed_from_db(sym)
                council_ctx["last_trade_opened_at"] = 0.0 if is_champ_quant else self.last_trade_opened_at
                is_ferrari = bool(getattr(self.config, "ferrari_mode_enabled", False))
                council_ctx["ferrari_mode_enabled"] = is_ferrari
                council_ctx["max_directional_cap"] = 15 if is_ferrari else 3
                deliberation = await self.council_arbiter.deliberate(sym, council_ctx)

                if not deliberation.is_approved:
                    veto_txt = str(deliberation.veto_reason or "").upper()
                    is_black_swan_veto = (
                        "BLACK_SWAN" in veto_txt
                        or "THIÊN NGA ĐEN" in veto_txt
                        or "CẢNH BÁO ĐỎ" in veto_txt
                        or (
                            getattr(deliberation, "sentiment_sentinel", None) is not None
                            and str(getattr(deliberation.sentiment_sentinel, "vote", "")).upper().endswith("VETO")
                        )
                    )
                    if is_black_swan_veto or not is_champ_quant:
                        logger.warning(
                            f"[COUNCIL VETO] Hội đồng lượng tử phủ quyết {sym} ({s.get('direction')}): {deliberation.veto_reason}"
                        )
                        continue
                    logger.info(
                        f"[CHAMP_QUANT_OVERRIDE] Giữ kèo deterministic {sym} ({s.get('archetype')}) qua đánh giá mềm Council ({deliberation.veto_reason})"
                    )

                s["council_transcript"] = deliberation.transcript
                s["council_debate_html"] = getattr(deliberation, "debate_html", "")
                s["deliberation"] = deliberation
                if not is_champ_quant:
                    s["confidence"] = deliberation.consensus_score
                    if deliberation.trade_parameters:
                        for k_param in ("leverage", "stop_loss", "take_profit_1", "take_profit_2", "take_profit_3"):
                            if k_param in deliberation.trade_parameters:
                                s[k_param] = deliberation.trade_parameters[k_param]
                if is_don_setup:
                    queued_don_slots += 1
                validated_setups.append(s)
            except Exception as e_delib:
                logger.debug(f"Council deliberation error on {sym}: {e_delib}")
                if is_don_setup:
                    queued_don_slots += 1
                validated_setups.append(s)

        # Sort by confidence descending
        validated_setups.sort(key=lambda x: x.get("confidence", 0), reverse=True)
        self.last_scan_results = validated_setups
        self.last_scan_skipped_symbols = skipped_symbols

        try:
            cache_file = os.path.join(getattr(self.config, "data_dir", "./data"), "ai_last_scan.json")
            os.makedirs(os.path.dirname(cache_file), exist_ok=True)
            with open(cache_file, "w", encoding="utf-8") as f_cache:
                json.dump({"scan_time": self.last_scan_time, "setups": validated_setups}, f_cache, ensure_ascii=False)
        except Exception as e_cache_save:
            logger.debug(f"Failed to persist AI scan results: {e_cache_save}")

        return validated_setups

    async def _emergency_close_and_verify(
        self, symbol: str, side: OrderSide, quantity: Decimal, client_order_id: str
    ) -> None:
        """Close residual position and verify exchange reports no meaningful amount."""
        await self.client.create_standard_order(
            symbol=symbol,
            side=side,
            order_type=OrderType.MARKET,
            quantity=quantity,
            client_order_id=client_order_id,
            reduce_only=True,
        )
        await asyncio.sleep(0.3)
        pos = await self.client.get_position(symbol)
        residual = abs(Decimal(str(pos.get("positionAmt", "0")))) if pos else Decimal("0")
        if residual > Decimal("0"):
            raise RuntimeError(f"Emergency close chưa xác nhận vị thế {symbol} về 0 (còn {residual})")

    async def execute_setup(self, setup: Dict[str, Any], bypass_cooldown: bool = False) -> Optional[Dict[str, Any]]:
        """Execute only a fresh, scanned setup while protected lifecycle is active."""
        gate_reason = self._execution_gate_reason()
        if gate_reason:
            return {"status": "SKIPPED", "reason": gate_reason}

        if not isinstance(setup, dict):
            return {"status": "ERROR", "reason": "AI setup phải là object"}
        required_fields = ("symbol", "direction", "entry_price", "stop_loss", "take_profit_1", "take_profit_2", "take_profit_3")
        if any(field not in setup for field in required_fields):
            return {"status": "ERROR", "reason": "AI setup thiếu trường bắt buộc"}
        source = str(setup.get("source", ""))
        trusted_sources = ("Gemini", "Quant Engine", "Quantum AI")
        if not any(source.startswith(ts) for ts in trusted_sources):
            return {"status": "ERROR", "reason": "AI setup không xuất phát từ kết quả scan đã xác thực"}
        if setup.get("has_setup") is not True or setup.get("risk_verdict") != "APPROVED":
            return {"status": "ERROR", "reason": "AI setup chưa được phê duyệt bởi bộ lọc rủi ro"}
        try:
            confidence = int(setup.get("confidence", 0))
        except (TypeError, ValueError):
            return {"status": "ERROR", "reason": "Confidence AI không hợp lệ"}
        if not 0 <= confidence <= 100 or confidence < self.min_confidence:
            return {"status": "ERROR", "reason": "AI setup chưa đạt ngưỡng confidence"}
        if not self._setup_is_current(setup):
            return {"status": "ERROR", "reason": "AI setup không khớp kết quả scan gần nhất hoặc đã hết hạn"}

        sym = str(setup["symbol"]).upper()
        if not re.fullmatch(r"[A-Z0-9]{2,20}USDT", sym):
            return {"status": "ERROR", "reason": "Symbol AI không hợp lệ"}
        direction = str(setup["direction"]).upper()
        if direction not in ("LONG", "SHORT"):
            return {"status": "ERROR", "reason": "Hướng giao dịch không hợp lệ"}

        # Check Per-symbol Cooldown (30 phút hoặc 4 tiếng nếu dính SL)
        sym_cd_rem = self.get_symbol_cooldown_remaining(sym)
        if sym_cd_rem > 0:
            was_loss = self.symbol_last_was_loss.get(sym, False)
            cd_type = "4 tiếng (triệt tiêu bẫy cay cú sau khi dính SL)" if was_loss else "30 phút"
            return {
                "status": "SKIPPED",
                "reason": f"SYMBOL_COOLDOWN: Đồng {sym} vừa đóng vị thế trong vòng {cd_type} (còn {sym_cd_rem}s làm nguội) để tránh bẫy trả thù lệnh (Revenge trading)",
            }

        # Check Weekend Liquidity Shield (Lá Chắn Thanh Khoản Cuối Tuần)
        now_utc = datetime.now(timezone.utc)
        vn_hour = (now_utc.hour + 7) % 24
        vn_day_shift = 1 if (now_utc.hour + 7) >= 24 else 0
        vn_weekday = (now_utc.weekday() + vn_day_shift) % 7
        is_weekend = (vn_weekday == 5) or (vn_weekday == 6) or (vn_weekday == 0 and vn_hour < 6)
        if is_weekend:
            is_major = sym in ("BTCUSDT", "ETHUSDT")
            if is_major:
                if confidence < 90:
                    return {
                        "status": "SKIPPED",
                        "reason": f"WEEKEND_LIQUIDITY_SHIELD: Cuối tuần chỉ cho phép giao dịch {sym} khi đạt chuẩn Sniper Master (>= 90%). Kèo hiện tại chỉ đạt {confidence}%.",
                    }
            else:
                vol_24h = float(setup.get("quote_volume_24h", setup.get("quoteVolume", 0.0)))
                if vol_24h < 100_000_000:
                    return {
                        "status": "SKIPPED",
                        "reason": f"WEEKEND_LIQUIDITY_SHIELD: Cuối tuần tự động đóng băng Altcoins thanh khoản mỏng ({sym} 24h Vol: ${vol_24h/1e6:.1f}M < $100M) để tránh bẫy quét râu nến ảo.",
                    }

        # Check Global Trade Interval (15 phút ở chế độ An Toàn; Bỏ qua khi BẬT Ferrari Mode)
        is_ferrari = getattr(self.config, "ferrari_mode_enabled", False)
        global_cd_rem = self.get_global_trade_interval_remaining()
        min_bypass_conf = 80 if is_ferrari else 92
        if not bypass_cooldown and not is_ferrari and global_cd_rem > 0 and confidence < min_bypass_conf:
            return {
                "status": "SKIPPED",
                "reason": f"GLOBAL_INTERVAL: Chế độ An Toàn đang giãn cách 15 phút giữa 2 lệnh (còn {global_cd_rem}s). Bật Ferrari Mode hoặc đợi hết đếm lùi.",
            }

        # Volatility / Macro Shock Halt Gate ("nằm im", blocks new entries during active crisis)
        try:
            from risk.market_regime_shield import global_market_regime_shield
            is_halt, halt_reason = global_market_regime_shield.is_volatility_halt_active()
            if is_halt:
                return {"status": "SKIPPED", "reason": f"VOLATILITY_HALT_SKIPPED: {halt_reason}"}
        except Exception:
            pass

        # Sentinel Black-Swan Gate
        try:
            sent_gate = await self.sentiment_guardian.analyze_symbol_sentiment(sym, direction)
            if getattr(sent_gate.verdict, "value", str(sent_gate.verdict)) == "REJECTED_BLACK_SWAN":
                reason_str = sent_gate.reasons[0] if sent_gate.reasons else "Cảnh báo thiên nga đen"
                try:
                    from telegram.dedicated_bot import get_dedicated_bot
                    bot = get_dedicated_bot()
                    if bot and bot.is_configured:
                        asyncio.create_task(
                            bot.notify_news_shield_event(
                                "BLACK_SWAN_VETO",
                                f"{sym} ({direction}): {reason_str}",
                            )
                        )
                except Exception:
                    pass
                return {"status": "SKIPPED", "reason": f"Bị chặn bởi Bộ Lọc Tin Tức Thiên Nga Đen: {reason_str}"}
        except Exception:
            pass

        try:
            entry_check = Decimal(str(setup["entry_price"]))
            sl_check = Decimal(str(setup["stop_loss"]))
            tp_check = [Decimal(str(setup[f"take_profit_{idx}"])) for idx in (1, 2, 3)]
        except Exception:
            return {"status": "ERROR", "reason": "Giá AI không hợp lệ"}
        if any(not value.is_finite() for value in [entry_check, sl_check, *tp_check]):
            return {"status": "ERROR", "reason": "Giá AI phải là số hữu hạn"}
        if entry_check <= 0 or (direction == "LONG" and not (sl_check < entry_check < tp_check[0] <= tp_check[1] <= tp_check[2])) or (direction == "SHORT" and not (sl_check > entry_check > tp_check[0] >= tp_check[1] >= tp_check[2])):
            return {"status": "ERROR", "reason": "Quan hệ Entry/SL/TP không hợp lệ"}

        # Check existing open positions & equity for adaptive capital-tier slots
        try:
            equity = Decimal(str(await self.client.get_account_equity()))
        except Exception as exc:
            return {"status": "ERROR", "reason": f"Không thể xác minh equity: {exc}"}
        if not equity.is_finite() or equity <= 0:
            return {"status": "ERROR", "reason": "Equity không hợp lệ hoặc bằng 0"}

        try:
            positions = await self.client.get_open_positions()
            all_open_orders_acct = await self.client.get_open_orders() if hasattr(self.client, "get_open_orders") else []
            open_pos_syms = {
                str(p.get("symbol", "")).upper()
                for p in (positions or [])
                if abs(float(p.get("positionAmt", 0))) > 1e-8 and p.get("symbol")
            }
            pending_lim_syms = {
                str(o.get("symbol", "")).upper()
                for o in (all_open_orders_acct or [])
                if not o.get("reduceOnly") and o.get("type") == "LIMIT" and o.get("symbol")
            }
            active_count = len(open_pos_syms | pending_lim_syms)
            if sym in open_pos_syms:
                return {"status": "SKIPPED", "reason": f"Dang co vi the {sym} tren san"}
            if sym in pending_lim_syms:
                return {"status": "SKIPPED", "reason": f"Dang co lenh LIMIT cho khop {sym} tren san"}
            is_ferrari = getattr(self.config, "ferrari_mode_enabled", False)
            limit = self._effective_max_slots(equity)
            if active_count >= limit:
                mode_label = "Ferrari Mode" if is_ferrari else "Quản trị vốn CHAMP_3SL_CLEAN"
                return {"status": "SKIPPED", "reason": f"Đã đạt hạn mức tối đa {limit} vị thế/chờ khớp đồng thời ({active_count}/{limit}) của {mode_label} để bảo toàn ký quỹ"}

            if str(setup.get("archetype") or "") == "DONCHIAN_20_4H_BREAKOUT":
                max_don_slots = int(getattr(getattr(self.config, "execution", None), "donchian_max_slots", 2) or 2)
                active_don_slots = self._count_active_donchian_slots(open_pos_syms | pending_lim_syms)
                if active_don_slots >= max_don_slots:
                    return {
                        "status": "SKIPPED",
                        "reason": f"DONCHIAN_CAP_VETO: Đã đạt trần tối đa {max_don_slots} vị thế Donchian đồng thời ({active_don_slots}/{max_don_slots}) để chừa slot cho Pullback.",
                    }

            # Directional Exposure Cap (Tuyệt đối tối đa 3 cùng chiều để triệt tiêu rủi ro quét râu hàng loạt)
            open_longs = len([p for p in (positions or []) if float(p.get("positionAmt", 0)) > 0])
            open_shorts = len([p for p in (positions or []) if float(p.get("positionAmt", 0)) < 0])
            max_directional = 4 if is_ferrari else 3
            if direction == "SHORT" and open_shorts >= max_directional:
                return {
                    "status": "SKIPPED",
                    "reason": f"DIRECTIONAL_CAP_VETO: Đã đạt trần tối đa {max_directional} vị thế SHORT. Chặn để phòng ngừa rủi ro Short Squeeze khi thị trường đảo chiều!",
                }
            if direction == "LONG" and open_longs >= max_directional:
                return {
                    "status": "SKIPPED",
                    "reason": f"DIRECTIONAL_CAP_VETO: Đã đạt trần tối đa {max_directional} vị thế LONG. Chặn để phòng ngừa rủi ro Long Squeeze khi thị trường đảo chiều!",
                }
        except Exception as e:
            return {"status": "ERROR", "reason": f"Khong the kiem tra vi the: {e}"}

        # Filter info
        try:
            filter_info = await self.client.get_symbol_filter(sym)
            price_filter = filter_info.tick_size
            step_size = filter_info.step_size
        except Exception as exc:
            return {"status": "ERROR", "reason": f"Không thể xác minh bộ lọc symbol: {exc}"}
        if price_filter <= 0 or step_size <= 0 or filter_info.min_qty <= 0 or filter_info.min_notional <= 0:
            return {"status": "ERROR", "reason": "Bộ lọc symbol không hợp lệ"}

        entry_p = Decimal(str(setup["entry_price"]))
        sl_p = Decimal(str(setup["stop_loss"]))
        tp1_p = Decimal(str(setup["take_profit_1"]))
        tp2_p = Decimal(str(setup["take_profit_2"]))
        tp3_p = Decimal(str(setup["take_profit_3"]))

        def _round_tick(val: Decimal, tick: Decimal) -> Decimal:
            if tick <= Decimal("0"):
                return val
            units = (val / tick).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
            return units * tick

        sl_p = _round_tick(sl_p, price_filter)

        # Protect against extreme Binance PERCENT_PRICE limits while preserving full 4.5R-5.5R swing TP2/TP3 targets
        if setup.get("direction") == "LONG":
            tp1_p = min(tp1_p, entry_p * Decimal("1.45"))
            tp2_p = min(tp2_p, entry_p * Decimal("1.45"))
            tp3_p = min(tp3_p, entry_p * Decimal("1.45"))
        else:
            tp1_p = max(tp1_p, entry_p * Decimal("0.55"))
            tp2_p = max(tp2_p, entry_p * Decimal("0.55"))
            tp3_p = max(tp3_p, entry_p * Decimal("0.55"))

        tp1_p = _round_tick(tp1_p, price_filter)
        tp2_p = _round_tick(tp2_p, price_filter)
        tp3_p = _round_tick(tp3_p, price_filter)

        # Safe Leverage Calculation (Zero Liquidation directive)
        sl_dist_pct = abs(entry_p - sl_p) / entry_p
        if sl_dist_pct <= Decimal("0"):
            return {"status": "ERROR", "reason": "Khoang cach SL bang 0"}

        is_ferrari = getattr(self.config, "ferrari_mode_enabled", False)
        # Cap strictly at 25x max (Default 20x, ceiling 25x as per crypto-trade-executor skill)
        configured_max = int(getattr(getattr(self.config, "risk", None), "max_leverage", 25))
        max_lev = min(25, max(15, configured_max if is_ferrari else 20))
        target_lev = 20 if is_ferrari else 15

        # Macro Bearish Panic Clamp for Altcoin Longs: Clamp leverage to 15x-18x
        try:
            from risk.market_regime_shield import global_market_regime_shield
            regime_cap = global_market_regime_shield.get_safe_leverage_ceiling(sym, setup["direction"])
            if regime_cap:
                max_lev = min(max_lev, regime_cap)
                target_lev = min(target_lev, 15)
        except Exception:
            pass

        safe_lev = min(max_lev, max(5, min(target_lev, int(Decimal("0.75") / sl_dist_pct))))
        side = PositionSide.LONG if setup["direction"] == "LONG" else PositionSide.SHORT
        order_side = OrderSide.BUY if side == PositionSide.LONG else OrderSide.SELL
        close_side = OrderSide.SELL if side == PositionSide.LONG else OrderSide.BUY

        # Calibrated Risk Budget:
        # - CHAMP_3SL_CLEAN Vol-Targeting mode: base risk_per_signal_pct (2.0%) * BTC Vol-Target [0.65..1.25] * Tail-ATR * Smooth Total-Eq DD [0.45..1.0], capped at max_calibrated_risk_pct (2.5%)
        # - Legacy mode fallback: Ferrari 1.8%, Single <= 1.5%, Multi <= 1.2%
        risk_cfg = getattr(self.config, "risk", None)
        exec_cfg = getattr(self.config, "execution", None)
        safe_risk = Decimal(str(getattr(risk_cfg, "risk_per_signal_pct", "1.5"))) / Decimal("100")
        vol_targeting_on = bool(getattr(exec_cfg, "vol_targeting_enabled", False))
        if vol_targeting_on:
            vol_mult = Decimal(str(setup.get("vol_target_mult") or getattr(self, "_last_btc_vol_mult", 1.0) or 1.0))
            v_min = Decimal(str(getattr(exec_cfg, "vol_target_min_mult", 0.65) or 0.65))
            v_max = Decimal(str(getattr(exec_cfg, "vol_target_max_mult", 1.25) or 1.25))
            vol_mult = max(v_min, min(v_max, vol_mult))
            atr_pct = Decimal(str(setup.get("atr_pct", 0.0) or 0.0))
            tail_mult = Decimal("0.85") if atr_pct > Decimal("5.0") else Decimal("1.0")
            dd_mult = self._get_smooth_dd_multiplier(equity)
            max_calib = Decimal(str(getattr(exec_cfg, "max_calibrated_risk_pct", 2.5) or 2.5)) / Decimal("100")
            risk_pct = min(max_calib, max(Decimal("0.005"), safe_risk * vol_mult * tail_mult * dd_mult))
        else:
            max_safe_risk = Decimal("0.015") if limit <= 1 else Decimal("0.012")
            risk_pct = Decimal("0.018") if is_ferrari else min(max_safe_risk, max(Decimal("0.006"), safe_risk))

        risk_budget = equity * risk_pct
        dollar_sl_dist = abs(entry_p - sl_p)
        raw_qty = (risk_budget / dollar_sl_dist).quantize(step_size)
        total_qty = max(filter_info.min_qty, raw_qty)

        # Institutional Notional Cap:
        # Small accounts (< $150) stay guarded at 1.5x NAV; normal accounts ($150+ / $5,000 demo) use configured max_notional_multiplier (default 4.0x).
        notional_mult = Decimal("1.50") if equity < Decimal("150") else Decimal(str(getattr(risk_cfg, "max_notional_multiplier", "4.0") or "4.0"))
        max_notional_cap = equity * notional_mult
        if total_qty * entry_p > max_notional_cap:
            clamped_qty = (max_notional_cap / entry_p).quantize(step_size)
            if clamped_qty >= filter_info.min_qty:
                total_qty = clamped_qty
                logger.info(f"🛡️ [INSTITUTIONAL SIZING] Khóa trần vị thế {sym} xuống {total_qty * entry_p:.2f}$ (Trần {notional_mult}x NAV)")

        # Avoid stacking duplicate pending LIMIT orders on the same symbol across scans
        try:
            open_sym_orders = await self.client.get_open_orders(sym)
            if any(not o.get("reduceOnly") and o.get("type") == "LIMIT" for o in (open_sym_orders or [])):
                return {"status": "SKIPPED", "reason": f"Dang co lenh LIMIT cho khop {sym} tren san"}
        except Exception:
            pass

        # Ensure notional meets minimum threshold without blowing up small accounts
        if total_qty * entry_p < filter_info.min_notional:
            min_req_qty = (filter_info.min_notional / entry_p).quantize(step_size)
            if min_req_qty * entry_p < filter_info.min_notional:
                min_req_qty += step_size
            total_qty = max(filter_info.min_qty, min_req_qty)

        use_limit_entry = str(setup.get("entry_order_type", "MARKET")).upper() == "LIMIT"

        # Small-account protection: in Safe Mode or Limit Pullback, never let Binance minNotional/minQty force >1.75x risk budget
        actual_risk = total_qty * dollar_sl_dist
        if (not is_ferrari or use_limit_entry) and (
            actual_risk > risk_budget * Decimal("1.75") or total_qty * entry_p > max_notional_cap * Decimal("1.15")
        ):
            return {
                "status": "SKIPPED",
                "reason": (
                    f"SMALL_CAP_MIN_NOTIONAL_VETO: {sym} minQty/minNotional ({total_qty * entry_p:.2f}$) "
                    f"gay rui ro ${actual_risk:.2f} > 1.75x ngan sach (${risk_budget:.2f})"
                ),
            }

        # Account configuration is part of safety gate, not best effort.
        try:
            await self.client.set_margin_type_cross(sym)
            applied_lev = await self.client.set_leverage(sym, safe_lev)
            if int(applied_lev) <= 0:
                return {"status": "ERROR", "reason": "Sàn không xác nhận mức đòn bẩy hợp lệ"}
            safe_lev = int(applied_lev)
        except Exception as exc:
            return {"status": "ERROR", "reason": f"Không thể cấu hình margin/leverage an toàn: {exc}"}

        sig_id = f"sig_ai_{sym}_{uuid.uuid4().hex[:6]}"
        now_iso = datetime.now(timezone.utc).isoformat()
        GeminiAutonomousTrader.in_flight_symbols.add(sym)
        try:
            limit_price = _round_tick(entry_p, price_filter) if use_limit_entry else None
            order_type_choice = OrderType.LIMIT if use_limit_entry else OrderType.MARKET

            # 1. Market or Maker Post-Only (GTX) Pullback Limit Entry
            ent_cid = f"ent_{sig_id[:8]}_{uuid.uuid4().hex[:4]}"
            try:
                ent_resp = await self.client.create_standard_order(
                    symbol=sym,
                    side=order_side,
                    order_type=order_type_choice,
                    quantity=total_qty,
                    price=limit_price,
                    client_order_id=ent_cid,
                    reduce_only=False,
                    post_only=use_limit_entry,
                )
                filled_order_id = str(ent_resp.get("orderId"))
                if not filled_order_id:
                    raise RuntimeError("Sàn không trả về orderId cho lệnh Entry")
            except Exception as exc:
                err_txt = str(exc)
                if use_limit_entry and ("-5022" in err_txt or "POST_ONLY" in err_txt.upper()):
                    if str(setup.get("archetype") or "") == "DONCHIAN_20_4H_BREAKOUT" and int(setup.get("last_4h_close_ms", 0) or 0) > 0:
                        self._donchian_attempted_bar_ms[sym] = int(setup["last_4h_close_ms"])
                    return {"status": "SKIPPED", "reason": f"GTX_POST_ONLY_REJECTED: Giá {sym} đã chạm vượt limit {limit_price}, hủy để tránh Taker fee"}
                return {"status": "ERROR", "reason": f"Đặt Entry thất bại: {exc}"}

            await asyncio.sleep(0.3)
            pos = await self.client.get_position(sym)
            actual_amt = abs(Decimal(str(pos.get("positionAmt", "0")))) if pos else Decimal("0")
            real_entry_p = Decimal(str(pos.get("entryPrice", entry_p))) if (pos and actual_amt > Decimal("0")) else (limit_price or entry_p)

            archetype_tag = str(setup.get("archetype") or "HYBRID_EMA_LIMIT_PULLBACK")
            if use_limit_entry and actual_amt <= Decimal("0"):
                if self.signal_repo and self.db:
                    try:
                        with self.db.get_connection() as conn:
                            ai_chat_id = -999001
                            ai_msg_id = self._next_ai_msg_id()
                            conn.execute(
                                """
                                INSERT OR IGNORE INTO messages (
                                    chat_id, message_id, sender_id, telegram_timestamp, received_at,
                                    raw_text, normalized_text
                                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                                """,
                                (ai_chat_id, ai_msg_id, ai_chat_id, now_iso, now_iso, f"AI Autonomous Limit ({archetype_tag}): {sym} {side.value}", f"AI Autonomous Limit ({archetype_tag}): {sym} {side.value}"),
                            )
                            conn.execute(
                                """
                                INSERT OR REPLACE INTO signals (
                                    signal_id, chat_id, message_id, symbol, side, state,
                                    entry_mode, entries_json, stop_loss, take_profits_json,
                                    leverage, margin_mode, risk_pct, created_at, updated_at
                                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                                """,
                                (
                                    sig_id, ai_chat_id, ai_msg_id, sym, side.value,
                                    "ENTRY_PENDING", "SINGLE", json.dumps([str(real_entry_p)]),
                                    float(sl_p), json.dumps([str(tp1_p), str(tp2_p), str(tp3_p)]), safe_lev,
                                    "CROSSED", float(risk_pct * Decimal("100")), now_iso, now_iso,
                                ),
                            )
                            conn.execute(
                                """
                                INSERT OR REPLACE INTO orders (
                                    client_order_id, signal_id, symbol, side, order_type,
                                    price, quantity, is_reduce_only, is_algo, exchange_order_id,
                                    status, filled_quantity, avg_fill_price, created_at, updated_at
                                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                                """,
                                (
                                    ent_cid, sig_id, sym, order_side.value, "LIMIT",
                                    float(real_entry_p), float(total_qty), 0, 0, filled_order_id,
                                    "NEW", 0.0, None, now_iso, now_iso,
                                ),
                            )
                            conn.execute(
                                """
                                INSERT INTO signal_timeline (signal_id, timestamp, event_type, description, payload_json)
                                VALUES (?, ?, ?, ?, ?)
                                """,
                                (
                                    sig_id, now_iso, "AI_LIMIT_PULLBACK_PLACED",
                                    f"Dat lenh Limit ({archetype_tag}) {side.value} {total_qty} {sym} @ {real_entry_p} (cho khop)",
                                    json.dumps({"source": setup.get("source"), "archetype": archetype_tag, "confidence": setup.get("confidence")}),
                                ),
                            )
                    except Exception as e_db:
                        logger.warning(f"Pending limit DB save warning: {e_db}")

                if archetype_tag == "DONCHIAN_20_4H_BREAKOUT" and int(setup.get("last_4h_close_ms", 0) or 0) > 0:
                    self._donchian_attempted_bar_ms[sym] = int(setup["last_4h_close_ms"])
                self.record_trade_opened(sym)
                return {
                    "status": "PENDING",
                    "signal_id": sig_id,
                    "symbol": sym,
                    "side": side.value,
                    "entry_order_type": "LIMIT",
                    "entry_price": float(real_entry_p),
                    "quantity": float(total_qty),
                    "leverage": safe_lev,
                    "stop_loss": float(sl_p),
                    "take_profits": [float(tp1_p), float(tp2_p), float(tp3_p)],
                    "rationale": setup.get("rationale"),
                    "confidence": setup.get("confidence"),
                    "source": setup.get("source"),
                    "risk_pct": round(float(risk_pct * Decimal("100")), 3),
                }

            if actual_amt <= Decimal("0"):
                return {"status": "ERROR", "reason": "Entry không tạo vị thế trên sàn"}
            total_qty = min(total_qty, actual_amt)

            # Ghi nhận ngay lập tức tín hiệu vào DB để luồng đối chiếu Reconciliation không coi đây là vị thế mồ côi
            ai_msg_id = self._next_ai_msg_id()
            if self.signal_repo and self.db:
                try:
                    with self.db.get_connection() as conn:
                        ai_chat_id = -999001
                        conn.execute(
                            """
                            INSERT OR IGNORE INTO messages (
                                chat_id, message_id, sender_id, telegram_timestamp, received_at,
                                raw_text, normalized_text
                            ) VALUES (?, ?, ?, ?, ?, ?, ?)
                            """,
                            (ai_chat_id, ai_msg_id, ai_chat_id, now_iso, now_iso, f"AI Autonomous Signal ({archetype_tag}): {sym} {side.value}", f"AI Autonomous Signal ({archetype_tag}): {sym} {side.value}")
                        )
                        conn.execute(
                            """
                            INSERT OR REPLACE INTO signals (
                                signal_id, chat_id, message_id, symbol, side, state,
                                entry_mode, entries_json, stop_loss, take_profits_json,
                                leverage, margin_mode, risk_pct, created_at, updated_at
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                sig_id, ai_chat_id, ai_msg_id, sym, side.value,
                                "OPEN_PROTECTED", "SINGLE", json.dumps([str(real_entry_p)]),
                                float(sl_p), json.dumps([str(tp1_p), str(tp2_p), str(tp3_p)]), safe_lev,
                                "CROSSED", float(risk_pct * Decimal("100")), now_iso, now_iso
                            )
                        )
                        conn.execute(
                            """
                            INSERT OR REPLACE INTO orders (
                                client_order_id, signal_id, symbol, side, order_type,
                                price, quantity, is_reduce_only, is_algo, exchange_order_id,
                                status, filled_quantity, avg_fill_price, created_at, updated_at
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                ent_cid, sig_id, sym, order_side.value, "MARKET",
                                float(real_entry_p), float(total_qty), 0, 0, filled_order_id,
                                "FILLED", float(total_qty), float(real_entry_p), now_iso, now_iso
                            )
                        )
                except Exception as e_db:
                    logger.warning(f"Immediate DB save warning: {e_db}")

            # 2. Protective Algo STOP_MARKET Order (100% Volume)
            sl_cid = f"sl_{sig_id[:8]}_{uuid.uuid4().hex[:4]}"
            try:
                sl_resp = await self.client.create_algo_order(
                    symbol=sym,
                    side=close_side,
                    order_type=OrderType.STOP_MARKET,
                    trigger_price=sl_p,
                    quantity=total_qty,
                    client_algo_id=sl_cid,
                    close_position=False,
                    reduce_only=True,
                )
            except Exception as exc:
                try:
                    await self.client.create_standard_order(
                        symbol=sym,
                        side=close_side,
                        order_type=OrderType.MARKET,
                        quantity=total_qty,
                        client_order_id=f"emg_{sig_id[:8]}_{uuid.uuid4().hex[:4]}",
                        reduce_only=True,
                    )
                except Exception as cleanup_exc:
                    return {"status": "ERROR", "reason": f"Đặt SL thất bại; emergency close cũng thất bại: {cleanup_exc}"}
                try:
                    pos_after_close = await self.client.get_position(sym)
                    residual = abs(Decimal(str(pos_after_close.get("positionAmt", "0")))) if pos_after_close else Decimal("0")
                    if residual > Decimal("0"):
                        return {"status": "ERROR", "reason": f"Đặt SL thất bại; emergency close chưa xác nhận vị thế về 0 (còn {residual})"}
                except Exception as verify_exc:
                    return {"status": "ERROR", "reason": f"Đặt SL thất bại; không xác minh được emergency close: {verify_exc}"}
                return {"status": "ERROR", "reason": f"Đặt SL thất bại; đã đóng khẩn cấp vị thế: {exc}"}
            sl_algo_id = str(sl_resp.get("algoId"))

            # 3. Smart Multi-Tier Take Profit Orders (40/30/30 for Donchian, 35/35/30 for Pullback, respecting min_notional)
            total_notional = total_qty * real_entry_p
            min_notional = getattr(filter_info, "min_notional", Decimal("5.0"))
            if min_notional <= Decimal("0"):
                min_notional = Decimal("5.0")

            tp1_pct_cfg = setup.get("tp1_pct_override")
            if tp1_pct_cfg is None:
                tp1_pct_cfg = float(getattr(exec_cfg, "tp1_target_weight_pct", 35.0) or 35.0)
            if total_notional >= Decimal("3.5") * min_notional:
                if float(tp1_pct_cfg) == 40.0:
                    w1, w2 = Decimal("0.40"), Decimal("0.30")
                elif float(tp1_pct_cfg) == 50.0:
                    w1, w2 = Decimal("0.50"), Decimal("0.30")
                else:
                    w1, w2 = Decimal("0.35"), Decimal("0.35")
                tp1_qty = (total_qty * w1).quantize(step_size)
                tp2_qty = (total_qty * w2).quantize(step_size)
                tp3_qty = total_qty - (tp1_qty + tp2_qty)
                if tp3_qty * tp3_p >= min_notional and tp3_qty >= filter_info.min_qty:
                    tps_to_place = [
                        (1, tp1_p, tp1_qty),
                        (2, tp2_p, tp2_qty),
                        (3, tp3_p, tp3_qty),
                    ]
                else:
                    tp1_qty = (total_qty * Decimal("0.50")).quantize(step_size)
                    tp2_qty = total_qty - tp1_qty
                    tps_to_place = [
                        (1, tp1_p, tp1_qty),
                        (2, tp2_p, tp2_qty),
                    ]
            elif total_notional >= Decimal("2.1") * min_notional:
                tp1_qty = (total_qty * Decimal("0.50")).quantize(step_size)
                tp2_qty = total_qty - tp1_qty
                if tp2_qty * tp2_p >= min_notional and tp2_qty >= filter_info.min_qty:
                    tps_to_place = [
                        (1, tp1_p, tp1_qty),
                        (2, tp2_p, tp2_qty),
                    ]
                else:
                    tps_to_place = [
                        (1, tp1_p, total_qty),
                    ]
            else:
                tps_to_place = [
                    (1, tp1_p, total_qty),
                ]

            placed_tps = []
            try:
                for idx, tp_px, tp_vol in tps_to_place:
                    tp_px = _round_tick(tp_px, price_filter)
                    tp_vol = (tp_vol // step_size) * step_size
                    if tp_vol < filter_info.min_qty or (tp_vol * tp_px < filter_info.min_notional):
                        raise RuntimeError(f"TP{idx} không đạt minQty/minNotional; từ chối vị thế thiếu bảo vệ")
                    tp_cid = f"tp_{sig_id[:8]}_{idx}_{uuid.uuid4().hex[:4]}"
                    tp_resp = await self.client.create_standard_order(
                        symbol=sym,
                        side=close_side,
                        order_type=OrderType.LIMIT,
                        quantity=tp_vol,
                        price=tp_px,
                        client_order_id=tp_cid,
                        reduce_only=True,
                    )
                    placed_tps.append({
                        "client_order_id": tp_cid,
                        "order_id": str(tp_resp.get("orderId")),
                        "price": float(tp_px),
                        "quantity": float(tp_vol),
                    })
            except Exception as exc:
                logger.warning(f"Lỗi khi đặt lệnh Take Profit cho {sym}: {exc}. Vị thế vẫn được bảo vệ bởi Stop Loss {sl_p}.")

            # 4. Save to Database
            if self.signal_repo and self.db:
                try:
                    with self.db.get_connection() as conn:
                        ai_chat_id = -999001
                        conn.execute(
                            """
                            INSERT OR IGNORE INTO messages (
                                chat_id, message_id, sender_id, telegram_timestamp, received_at,
                                raw_text, normalized_text
                            ) VALUES (?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                ai_chat_id,
                                ai_msg_id,
                                ai_chat_id,
                                now_iso,
                                now_iso,
                                f"AI Autonomous Signal: {sym} {side.value}",
                                f"AI Autonomous Signal: {sym} {side.value}",
                            ),
                        )

                        tps_saved_json = json.dumps([str(tp_item[1]) for tp_item in tps_to_place])
                        conn.execute(
                            """
                            INSERT INTO signals (
                                signal_id, chat_id, message_id, symbol, side, state,
                                entry_mode, entries_json, stop_loss, take_profits_json,
                                leverage, margin_mode, risk_pct, created_at, updated_at
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            ON CONFLICT(signal_id) DO UPDATE SET
                                take_profits_json = excluded.take_profits_json,
                                stop_loss = excluded.stop_loss,
                                state = excluded.state,
                                updated_at = excluded.updated_at
                            """,
                            (
                                sig_id,
                                ai_chat_id,
                                ai_msg_id,
                                sym,
                                side.value,
                                "OPEN_PROTECTED",
                                "SINGLE",
                                json.dumps([str(real_entry_p)]),
                                float(sl_p),
                                tps_saved_json,
                                safe_lev,
                                "CROSSED",
                                float(risk_pct * Decimal("100")),
                                now_iso,
                                now_iso,
                            ),
                        )

                        conn.execute(
                            """
                            INSERT INTO orders (
                                client_order_id, signal_id, symbol, side, order_type,
                                price, quantity, is_reduce_only, is_algo, exchange_order_id,
                                status, filled_quantity, avg_fill_price, created_at, updated_at
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            ON CONFLICT(client_order_id) DO UPDATE SET
                                exchange_order_id = excluded.exchange_order_id,
                                status = excluded.status,
                                filled_quantity = excluded.filled_quantity,
                                avg_fill_price = excluded.avg_fill_price,
                                updated_at = excluded.updated_at
                            """,
                            (
                                ent_cid, sig_id, sym, order_side.value, order_type_choice.value,
                                float(real_entry_p), float(total_qty), 0, 0, filled_order_id,
                                "FILLED", float(total_qty), float(real_entry_p), now_iso, now_iso,
                            ),
                        )

                        conn.execute(
                            """
                            INSERT INTO orders (
                                client_order_id, signal_id, symbol, side, order_type,
                                trigger_price, quantity, is_reduce_only, is_algo, exchange_order_id,
                                status, filled_quantity, created_at, updated_at
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            ON CONFLICT(client_order_id) DO UPDATE SET
                                exchange_order_id = excluded.exchange_order_id,
                                status = excluded.status,
                                filled_quantity = excluded.filled_quantity,
                                updated_at = excluded.updated_at
                            """,
                            (
                                sl_cid, sig_id, sym, close_side.value, "STOP_MARKET",
                                float(sl_p), float(total_qty), 1, 1, sl_algo_id,
                                "NEW", 0.0, now_iso, now_iso,
                            ),
                        )

                        for tp in placed_tps:
                            conn.execute(
                                """
                                INSERT INTO orders (
                                    client_order_id, signal_id, symbol, side, order_type,
                                    price, quantity, is_reduce_only, is_algo, exchange_order_id,
                                    status, filled_quantity, created_at, updated_at
                                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                                ON CONFLICT(client_order_id) DO UPDATE SET
                                    exchange_order_id = excluded.exchange_order_id,
                                    status = excluded.status,
                                    filled_quantity = excluded.filled_quantity,
                                    updated_at = excluded.updated_at
                                """,
                                (
                                    tp["client_order_id"], sig_id, sym, close_side.value, "LIMIT",
                                    tp["price"], tp["quantity"], 1, 0, tp["order_id"],
                                    "NEW", 0.0, now_iso, now_iso,
                                ),
                            )

                        conn.execute(
                            """
                            INSERT INTO signal_timeline (signal_id, timestamp, event_type, description, payload_json)
                            VALUES (?, ?, ?, ?, ?)
                            """,
                            (
                                sig_id,
                                now_iso,
                                "AI_AUTONOMOUS_TRADE_EXECUTED",
                                f"Gemini Quant AI tu dong khop {side.value} {total_qty} {sym} @ {real_entry_p}. Ly do: {setup.get('rationale')} (Do tin cay: {setup.get('confidence')}% | Nguon: {setup.get('source')})",
                                json.dumps({"source": setup.get("source"), "archetype": archetype_tag, "confidence": setup.get("confidence")}),
                            ),
                        )
                except Exception as e_db:
                    logger.error(f"Error persisting AI signal to database: {e_db}")

            try:
                from services.alert_service import AlertLevel, AlertService
                AlertService.get_instance().add_alert(
                    AlertLevel.INFO,
                    f"🚀 VÀO LỆNH AI: {sym} {side.value}",
                    f"Đã khớp {side.value} {total_qty} {sym} @ {real_entry_p} | SL: {sl_p} | TP1: {tp1_p}. Độ tin cậy: {setup.get('confidence')}%",
                    "AI_QUANT",
                )
                debate_html = setup.get("council_debate_html")
                if not debate_html and "deliberation" in setup:
                    debate_html = getattr(setup["deliberation"], "debate_html", "")
                if debate_html:
                    alert_svc = AlertService.get_instance()
                    if hasattr(alert_svc, "_notifier") and alert_svc._notifier:
                        notifier = alert_svc._notifier
                        if hasattr(notifier, "send_debate"):
                            asyncio.create_task(notifier.send_debate(debate_html))
                        elif hasattr(notifier, "notify"):
                            asyncio.create_task(notifier.notify(debate_html, parse_mode="html"))
            except Exception as e_broadcast:
                logger.debug(f"Debate broadcast notification failed: {e_broadcast}")

            self.record_trade_opened(sym)

            return {
                "status": "SUCCESS",
                "signal_id": sig_id,
                "symbol": sym,
                "side": side.value,
                "entry_price": float(real_entry_p),
                "quantity": float(total_qty),
                "leverage": safe_lev,
                "stop_loss": float(sl_p),
                "take_profits": [float(tp_item[1]) for tp_item in tps_to_place],
                "rationale": setup.get("rationale"),
                "confidence": setup.get("confidence"),
                "source": setup.get("source"),
                "risk_pct": round(float(risk_pct * Decimal("100")), 3),
            }
        finally:
            GeminiAutonomousTrader.in_flight_symbols.discard(sym)

    async def scan_and_auto_trade(self) -> Dict[str, Any]:
        """Runs one full autonomous scan cycle and fills available Top-N slots safely."""
        setups = await self.scan_market()
        scan_meta = {
            "skipped_symbols": self.last_scan_skipped_symbols,
            "symbol_validation_error": self.last_scan_symbol_validation_error,
        }
        if not setups:
            return {"scanned": len(self.watchlist), "setups_found": 0, "executed": None, "executed_list": [], **scan_meta}

        valid_setups = [s for s in setups if s.get("confidence", 0) >= self.min_confidence]
        if not valid_setups:
            return {"scanned": len(self.watchlist), "setups_found": len(setups), "executed": None, "executed_list": [], **scan_meta}

        executed_list: List[Dict[str, Any]] = []
        best_setup = valid_setups[0]
        first_res: Optional[Dict[str, Any]] = None

        if self.enabled and not self._execution_gate_reason():
            champ_multi = bool(
                getattr(getattr(self.config, "execution", None), "hybrid_use_2h_trigger", False)
                or getattr(getattr(self.config, "execution", None), "donchian_breakout_enabled", False)
            )
            for idx_cand, cand in enumerate(valid_setups):
                # Allow same-scan multi-slot Limit placement in CHAMP_3SL_CLEAN while still checking first trade gate cleanly
                res = await self.execute_setup(cand, bypass_cooldown=(champ_multi and idx_cand > 0 and len(executed_list) > 0))
                if first_res is None:
                    first_res = res
                if res and res.get("status") in ("SUCCESS", "PENDING"):
                    executed_list.append(res)
                    best_setup = cand
                    continue
                if res and "hạn mức tối đa" in str(res.get("reason", "")):
                    break

        return {
            "scanned": len(self.watchlist),
            "setups_found": len(setups),
            "best_setup": best_setup,
            "executed": executed_list[0] if executed_list else first_res,
            "executed_list": executed_list,
            **scan_meta,
        }

    async def evaluate_and_broadcast_debate(
        self,
        symbol: str,
        custom_params: Optional[Dict[str, Any]] = None,
        broadcast: bool = True,
    ) -> Any:
        """
        Kích hoạt Hội Đồng Lượng Tử AI thẩm định và phát sóng trực tiếp cuộc tranh luận
        5 đặc vụ lên Telegram theo yêu cầu on-demand hoặc qua lệnh chat.
        """
        sym = symbol.upper().replace("/", "").replace(":", "")
        market_data = dict(custom_params or {})

        # Tự động nạp giá hiện tại từ sàn nếu chưa có
        if "current_price" not in market_data and "entry_price" not in market_data and self.client:
            try:
                px = await self.client.get_symbol_price(sym)
                if px and float(px) > 0:
                    market_data["current_price"] = float(px)
            except Exception:
                pass

        deliberation = await self.council_arbiter.deliberate(sym, market_data)

        if broadcast and getattr(deliberation, "debate_html", None):
            try:
                from services.alert_service import AlertService
                alert_svc = AlertService.get_instance()
                if hasattr(alert_svc, "_notifier") and alert_svc._notifier:
                    notifier = alert_svc._notifier
                    if hasattr(notifier, "send_debate"):
                        await notifier.send_debate(deliberation.debate_html)
                    elif hasattr(notifier, "notify"):
                        await notifier.notify(deliberation.debate_html, parse_mode="html")
            except Exception as e_broadcast:
                logger.debug(f"evaluate_and_broadcast_debate broadcast notice: {e_broadcast}")

        return deliberation
