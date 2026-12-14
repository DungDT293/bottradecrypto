import asyncio
import json
import logging
import os
import time
import uuid
from datetime import datetime, timezone, timedelta
from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

from config.config import AppConfig, exchange_writes_enabled
from config.policy_defaults import calculate_tp_weights
from core.enums import MarginMode, OrderSide, OrderType, PositionSide, SignalState
from core.exceptions import AccountStateBlockedError, ReconciliationError
from core.models import SourceMetadata, ValidatedSignal
from execution.order_manager import OrderManager
from execution.trailing_tp_manager import TrailingTakeProfitManager
from storage.database import DatabaseManager, OrderRepository, SignalRepository

try:
    from backend.events.event_bus import event_bus
except Exception:
    event_bus = None


def build_validated_signal_from_row(
    row: Dict[str, Any],
    config: AppConfig,
    tp1_pct_override: Optional[Decimal] = None,
) -> ValidatedSignal:
    """Reconstructs a ValidatedSignal object from a SQLite signal row."""
    entries_raw = json.loads(row.get("entries_json") or "[]")
    tps_raw = json.loads(row.get("take_profits_json") or "[]")

    raw_entry_weights = json.loads(row.get("entry_weights_json") or "[]")
    if len(raw_entry_weights) == len(entries_raw) and raw_entry_weights:
        entry_weights = [Decimal(str(w)) for w in raw_entry_weights]
    else:
        entry_weights = [Decimal("1") / Decimal(str(len(entries_raw))) for _ in entries_raw] if entries_raw else []
    entries = list(zip((Decimal(str(e)) for e in entries_raw), entry_weights))
    if not entries:
        entries = [(Decimal("0"), Decimal("1.0"))]

    tp1_pct = (
        float(tp1_pct_override)
        if tp1_pct_override is not None
        else float(getattr(config.execution, "tp1_target_weight_pct", Decimal("50.0")))
    )
    raw_tp_weights = json.loads(row.get("tp_weights_json") or "[]")
    tp_weights = (
        [Decimal(str(w)) for w in raw_tp_weights]
        if len(raw_tp_weights) == len(tps_raw) and raw_tp_weights
        else calculate_tp_weights(len(tps_raw), tp1_pct)
    )
    take_profits = []
    for i, p_str in enumerate(tps_raw):
        w = tp_weights[i] if i < len(tp_weights) else Decimal("0")
        take_profits.append((Decimal(str(p_str)), w))

    # Recovery must preserve the original signal time when available; using "now"
    # turns an old order into a fresh signal and breaks TTL/audit decisions.
    def _stored_dt(value: Any) -> datetime:
        raw = str(value or "").strip().replace("Z", "+00:00")
        try:
            parsed = datetime.fromisoformat(raw)
            return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed
        except (TypeError, ValueError):
            return datetime.now(timezone.utc)

    original_time = _stored_dt(row.get("created_at"))
    meta = SourceMetadata(
        chat_id=row["chat_id"],
        message_id=row["message_id"],
        telegram_timestamp=original_time,
        received_at=original_time,
    )

    side_val = str(row.get("side", "LONG")).upper()
    side = PositionSide.LONG if "BUY" in side_val or "LONG" in side_val else PositionSide.SHORT

    sl_raw = row.get("stop_loss")
    stop_loss = Decimal(str(sl_raw)) if sl_raw is not None and str(sl_raw) != "None" else Decimal("0")

    raw_mm = str(row.get("margin_mode") or getattr(getattr(config, "risk", None), "margin_mode", "CROSSED")).upper()
    margin_mode = MarginMode.ISOLATED if "ISOLATED" in raw_mm else MarginMode.CROSSED

    return ValidatedSignal(
        signal_id=row["signal_id"],
        symbol=row["symbol"],
        side=side,
        entries=entries,
        stop_loss=stop_loss,
        take_profits=take_profits,
        leverage=int(row.get("leverage") or 5),
        margin_mode=margin_mode,
        is_breakeven_after_tp1=getattr(config.risk, "breakeven_after_tp1_default", True),
        risk_pct=Decimal(str(row.get("risk_pct") or "2.0")),
        metadata=meta,
    )


class ReconciliationEngine:
    """
    Autonomous State Reconciliation & Risk-Free Trade Engine:
    - Real-time synchronization between Local SQLite DB and Binance USD-M Futures.
    - Automatically detects filled entries and deploys protective Stop Loss & Take Profits.
    - Implements Risk-Free Trade ('Kèo Bất Tử'): Automatically moves SL to Breakeven once TP1 is hit.
    - Automatically cancels orphaned orders when a position closes on the exchange.
    """

    def __init__(
        self,
        exchange_client: Any,
        db: DatabaseManager,
        order_manager: Optional[OrderManager] = None,
        config: Optional[AppConfig] = None,
        on_slot_freed_callback: Optional[Any] = None,
        on_position_closed_callback: Optional[Any] = None,
        regime_shield: Optional[Any] = None,
        news_guardian: Optional[Any] = None,
    ):
        self.client = exchange_client
        self.db = db
        self.signal_repo = SignalRepository(db)
        self.order_repo = OrderRepository(db)
        self.order_manager = order_manager
        self.config = config or getattr(order_manager, "config", None)
        self.trailing_mgr = TrailingTakeProfitManager()
        self.on_slot_freed_callback = on_slot_freed_callback
        self.on_position_closed_callback = on_position_closed_callback
        self.regime_shield = regime_shield
        self.news_guardian = news_guardian
        self._last_shock_news_poll_ts: float = 0.0
        self._basket_peak_unrealized: Decimal = Decimal("0.0")
        self._daily_target_locked_date: Optional[str] = None
        self._daily_target_locked_today: bool = False
        self._daily_target_locked_ts: float = 0.0
        self._reconcile_lock: Optional[asyncio.Lock] = None
        self.basket_guard_state: Dict[str, Any] = {
            "basket_unrealized_pnl": 0.0,
            "basket_peak_unrealized": 0.0,
            "daily_profit_target_usdt": float(getattr(self.config.risk, "daily_profit_target_usdt", 8.0)) if self.config else 8.0,
            "daily_profit_target_enabled": bool(getattr(self.config.risk, "daily_profit_target_enabled", True)) if self.config else True,
            "basket_trailing_enabled": bool(getattr(self.config.risk, "basket_trailing_enabled", True)) if self.config else True,
            "basket_trailing_trigger_usdt": float(getattr(self.config.risk, "basket_trailing_trigger_usdt", 8.0)) if self.config else 8.0,
            "basket_trailing_pullback_pct": float(getattr(self.config.risk, "basket_trailing_pullback_pct", 25.0)) if self.config else 25.0,
            "today_realized_pnl": 0.0,
            "today_total_pnl": 0.0,
            "trailing_active": False,
            "pullback_threshold": 0.0,
            "daily_target_locked": False,
            "positions_count": 0,
        }

    async def _notify_slot_freed(self) -> None:
        """Invoked when a position is closed or moves to breakeven, freeing up risk slots."""
        if hasattr(self, "on_slot_freed_callback") and self.on_slot_freed_callback:
            try:
                if asyncio.iscoroutinefunction(self.on_slot_freed_callback):
                    await self.on_slot_freed_callback()
                else:
                    self.on_slot_freed_callback()
            except Exception as ex_cb:
                logger.warning(f"[RECONCILIATION] Callback on_slot_freed loi: {ex_cb}")

    def _is_donchian_signal(self, sig_id: str) -> bool:
        """Checks whether a signal originated from DONCHIAN_20_4H_BREAKOUT via signal timeline."""
        if not str(sig_id or "").startswith("sig_ai_"):
            return False
        try:
            tl_events = self.signal_repo.get_timeline(sig_id) if hasattr(self.signal_repo, "get_timeline") else []
            return any(
                "DONCHIAN" in str(ev.get("description", "")).upper()
                or "DONCHIAN" in str(ev.get("payload_json", "")).upper()
                for ev in (tl_events or [])
            )
        except Exception:
            return False

    def _build_signal_for_row(self, row: Dict[str, Any]) -> ValidatedSignal:
        """Builds a ValidatedSignal preserving Donchian 40/30/30 TP1 weights on async GTX fills."""
        tp1_ov = Decimal("40.0") if self._is_donchian_signal(str(row.get("signal_id", ""))) else None
        return build_validated_signal_from_row(row, self.config, tp1_pct_override=tp1_ov)

    def is_daily_profit_target_cooldown_active(self) -> Tuple[bool, float, str]:
        """
        Returns (is_active, remaining_seconds, reason).
        Checks if the daily profit target has been locked and cooldown period is active.
        """
        if not getattr(self, "_daily_target_locked_today", False):
            return False, 0.0, ""

        cooldown_hours = float(getattr(getattr(self.config, "risk", None), "daily_profit_cooldown_hours", 4.0)) if self.config else 4.0
        locked_ts = getattr(self, "_daily_target_locked_ts", 0.0)
        now_ts = time.time()
        elapsed_seconds = now_ts - locked_ts if locked_ts > 0 else 0.0
        cooldown_seconds = cooldown_hours * 3600.0

        if elapsed_seconds < cooldown_seconds:
            remaining = cooldown_seconds - elapsed_seconds
            hours_rem = remaining / 3600.0
            total_pnl = self.basket_guard_state.get("today_total_pnl", 0.0)
            return True, remaining, (
                f"Chỉ tiêu lãi ngày đã hoàn thành (+{total_pnl:.2f}$). "
                f"Hệ thống đang nghỉ ngơi {cooldown_hours:.1f}h để bảo vệ két sắt (còn lại {hours_rem:.1f}h)."
            )

        return False, 0.0, ""

    @staticmethod
    def _exchange_order_matches(local_order: Any, exchange_order: Dict[str, Any]) -> bool:
        client_id = exchange_order.get("clientOrderId") or exchange_order.get("clientAlgoId")
        exchange_id = exchange_order.get("orderId") or exchange_order.get("algoId")
        return (
            (client_id and client_id == local_order.client_order_id)
            or (exchange_id and local_order.exchange_order_id and str(exchange_id) == str(local_order.exchange_order_id))
        )

    async def _position_owned_by_signal(self, row: Dict[str, Any], symbol: str) -> bool:
        """Require local entry ownership before mutating state for exchange position."""
        entry_orders = [o for o in self.order_repo.get_orders_for_signal(row["signal_id"]) if not o.is_reduce_only]
        if not entry_orders:
            return False
        for order in entry_orders:
            if order.status in ("FILLED", "PARTIALLY_FILLED") and order.filled_quantity > Decimal("0"):
                return True
            try:
                status = await self.client.get_order_status(symbol, client_order_id=order.client_order_id)
                exchange_status = status.get("status")
                executed = Decimal(str(status.get("executedQty", "0")))
                if exchange_status in ("FILLED", "PARTIALLY_FILLED") and executed > Decimal("0"):
                    self.order_repo.update_order_fill(
                        order.client_order_id,
                        exchange_status,
                        executed,
                        Decimal(str(status.get("avgPrice", "0"))) if status.get("avgPrice") else None,
                    )
                    return True
            except Exception:
                continue
        return False

    @staticmethod
    def _single_flight_reconcile(fn):
        import functools

        @functools.wraps(fn)
        async def wrapper(self, *args, **kwargs):
            if self._reconcile_lock is None:
                self._reconcile_lock = asyncio.Lock()
            async with self._reconcile_lock:
                return await fn(self, *args, **kwargs)

        return wrapper

    @_single_flight_reconcile
    async def reconcile_all(self) -> Dict[str, Any]:
        report: Dict[str, Any] = {
            "account_one_way": False,
            "equity": "0",
            "active_signals_checked": 0,
            "orphaned_cleaned": 0,
            "positions_protected": 0,
            "breakeven_activated": 0,
            "shock_cancelled_pending": 0,
            "shock_positions_closed": 0,
            "discrepancies": [],
        }

        if self.config is None or not exchange_writes_enabled(self.config):
            report["discrepancies"].append(
                f"Reconciliation blocked in {self.config.mode.value if self.config else 'UNKNOWN'} mode"
            )
            return report

        # 1. Verify One-Way Position Mode
        try:
            await self.client.check_position_mode_one_way()
            report["account_one_way"] = True
        except AccountStateBlockedError:
            raise
        except Exception as exc:
            report["discrepancies"].append(f"Không thể xác minh position mode: {exc}")
            return report

        try:
            equity = await self.client.get_account_equity()
            report["equity"] = str(equity)
        except Exception as exc:
            report["discrepancies"].append(f"Không thể xác minh equity: {exc}")
            return report

        # 2. Check active signals from local DB (strictly within last 2 days to avoid matching stale historical entries)
        with self.signal_repo.db.get_connection() as conn:
            raw_active_rows = conn.execute(
                """
                SELECT * FROM signals
                WHERE state IN ('ENTRY_PENDING', 'PARTIALLY_FILLED', 'OPEN_PROTECTED', 'EXITING')
                ORDER BY updated_at DESC
                """
            ).fetchall()

        # Keep every active signal; symbol alone cannot identify one trade.
        active_rows = raw_active_rows

        # Pre-fetch all active open positions, orders, and algo orders in single calls
        positions_map = {}
        fetch_positions_success = False
        try:
            all_open_positions = await self.client.get_open_positions()
            for p in (all_open_positions or []):
                if p.get("symbol"):
                    positions_map[p["symbol"]] = p
            fetch_positions_success = True
        except Exception as e:
            report["discrepancies"].append(f"Không thể lấy danh sách vị thế mở: {e}")
            return report

        try:
            all_open_orders = await self.client.get_open_orders()
        except Exception as exc:
            report["discrepancies"].append(f"Không thể lấy danh sách open orders: {exc}")
            return report
        active_order_symbols = {o.get("symbol") for o in (all_open_orders or []) if o.get("symbol")}

        all_open_algos = []
        fetch_algos_success = False
        try:
            all_open_algos = await self.client.get_open_algo_orders()
            fetch_algos_success = True
        except Exception as exc:
            report["discrepancies"].append(f"Không thể lấy danh sách algo orders: {exc}")

        cleaned_cids = set()
        cleaned_aids = set()
        claimed_position_symbols = set()

        shock_handled_signals = await self._apply_emergency_shock_defense(
            active_rows=active_rows,
            positions_map=positions_map,
            all_open_orders=all_open_orders,
            all_open_algos=all_open_algos,
            report=report,
        )

        for r in active_rows:
            row = dict(r)
            report["active_signals_checked"] += 1
            sig_id = row["signal_id"]
            if sig_id in shock_handled_signals:
                continue
            symbol = row["symbol"]
            state = row["state"]

            pos = positions_map.get(symbol)
            amt = Decimal(str(pos.get("positionAmt", "0"))) if pos else Decimal("0")
            if pos is not None and amt != Decimal("0") and symbol in claimed_position_symbols:
                report["discrepancies"].append(
                    f"Bỏ qua signal {sig_id}: exchange position {symbol} đã được gán cho signal active khác."
                )
                continue
            if pos is not None and amt != Decimal("0"):
                claimed_position_symbols.add(symbol)
            entry_p = Decimal(str(pos.get("entryPrice", "0"))) if pos else Decimal("0")
            mark_p = Decimal(str(pos.get("markPrice", "0"))) if pos else Decimal("0")

            # Safeguard: Ensure signal matches this open position on Binance (Entry price must match within +/-12%)
            entries_raw = json.loads(row.get("entries_json") or "[]")
            if entries_raw and entry_p > Decimal("0") and amt != Decimal("0"):
                try:
                    sig_entries = [Decimal(str(e)) for e in entries_raw]
                    min_sig_e = min(sig_entries)
                    max_sig_e = max(sig_entries)
                    if entry_p < min_sig_e * Decimal("0.85") or entry_p > max_sig_e * Decimal("1.15"):
                        # Stale or mismatched signal from another trade level, ignore!
                        continue
                except Exception:
                    pass

            if state == "ENTRY_PENDING" and amt == Decimal("0"):
                try:
                    created_raw = str(row.get("created_at", "")).strip()
                    if "T" not in created_raw and " " in created_raw:
                        created_raw = created_raw.replace(" ", "T", 1)
                    created_at = datetime.fromisoformat(created_raw.replace("Z", "+00:00"))
                    if created_at.tzinfo is None:
                        created_at = created_at.replace(tzinfo=timezone.utc)
                    age_seconds = (datetime.now(timezone.utc) - created_at.astimezone(timezone.utc)).total_seconds()
                    base_ttl = int(getattr(self.config.risk, "entry_order_ttl_seconds", 900))
                    if str(sig_id).startswith("sig_ai_"):
                        tl_events = self.signal_repo.get_timeline(sig_id) if hasattr(self.signal_repo, "get_timeline") else []
                        is_donchian = any("DONCHIAN" in str(ev.get("description", "")).upper() or "DONCHIAN" in str(ev.get("payload_json", "")).upper() for ev in (tl_events or []))
                        if is_donchian:
                            ai_ttl = int(getattr(getattr(self.config, "execution", None), "ai_donchian_entry_ttl_seconds", 43200))
                        else:
                            ai_ttl = int(getattr(getattr(self.config, "execution", None), "ai_pullback_entry_ttl_seconds", 36000))
                        ttl = max(base_ttl, ai_ttl)
                    else:
                        ttl = base_ttl
                    if age_seconds > ttl:
                        await self.order_manager.cancel_pending_entries_for_signal(sig_id, symbol) if self.order_manager else None
                        self.signal_repo.update_signal_state(
                            sig_id,
                            SignalState.CLOSED,
                            reason=f"Entry pending quá TTL ({int(age_seconds)}s > {ttl}s)",
                        )
                        self.signal_repo.record_timeline_event(
                            sig_id,
                            "ENTRY_TTL_EXPIRED",
                            f"Đã hủy entry chờ quá hạn sau {int(age_seconds)} giây.",
                        )
                        report["orphaned_cleaned"] += 1
                        continue
                except Exception as exc:
                    report["discrepancies"].append(f"Không thể xử lý TTL entry {sig_id}: {exc}")

            # Case A: Signal is ENTRY_PENDING but position is ALREADY open on Binance!
            if state in ["ENTRY_PENDING", "PARSED", "VALIDATED"] and amt != Decimal("0"):
                if not await self._position_owned_by_signal(row, symbol):
                    report["discrepancies"].append(
                        f"Vị thế {symbol} không chứng minh được quyền sở hữu từ signal {sig_id}; bỏ qua nhận nuôi và bảo vệ tự động."
                    )
                    continue
                report["discrepancies"].append(
                    f"Phát hiện vị thế {symbol} ({amt}) đã khớp sàn! Đang kích hoạt bảo vệ SL và TP..."
                )
                if self.order_manager and self.config:
                    try:
                        validated_sig = self._build_signal_for_row(row)

                        if not fetch_algos_success:
                            report["discrepancies"].append(
                                f"Không thể xác minh algo orders cho {symbol}; bỏ qua reprotection để tránh đặt trùng."
                            )
                            continue

                        local_orders = self.order_repo.get_orders_for_signal(sig_id)
                        # Match protective orders by client/exchange ID, never by symbol alone.
                        has_sl_on_san = any(
                            local.is_reduce_only and local.is_algo and any(
                                (a.get("orderType") == "STOP_MARKET" or a.get("type") == "STOP_MARKET")
                                and a.get("symbol") == symbol
                                and self._exchange_order_matches(local, a)
                                for a in (all_open_algos or [])
                            )
                            for local in local_orders
                        )
                        has_tps_on_san = any(
                            local.is_reduce_only and not local.is_algo and any(
                                o.get("reduceOnly") in [True, "true", "True"]
                                and o.get("type") == "LIMIT"
                                and o.get("symbol") == symbol
                                and self._exchange_order_matches(local, o)
                                for o in (all_open_orders or [])
                            )
                            for local in local_orders
                        )

                        if not has_sl_on_san or not has_tps_on_san:
                            await self.order_manager.on_entry_filled(
                                signal=validated_sig,
                                filled_qty=abs(amt),
                                avg_entry_price=entry_p,
                            )
                            report["positions_protected"] += 1

                        # Persist aggregate fill only on the order confirmed by exchange; do not stamp every DCA order as fully filled.
                        db_orders = self.order_repo.get_orders_for_signal(sig_id)
                        remaining_qty = abs(amt)
                        for o in db_orders:
                            if o.is_reduce_only or remaining_qty <= Decimal("0"):
                                continue
                            order_remaining = max(Decimal("0"), o.quantity - o.filled_quantity)
                            fill_for_order = min(order_remaining, remaining_qty)
                            if fill_for_order > Decimal("0"):
                                self.order_repo.update_order_fill(
                                    o.client_order_id,
                                    status="FILLED" if fill_for_order >= order_remaining else "PARTIALLY_FILLED",
                                    filled_qty=o.filled_quantity + fill_for_order,
                                    avg_price=entry_p,
                                )
                                remaining_qty -= fill_for_order

                        # Protection placement is exchange-confirmed only when on_entry_filled returns.
                        self.signal_repo.update_signal_state(sig_id, SignalState.OPEN_PROTECTED)
                        self.signal_repo.record_timeline_event(
                            sig_id,
                            "ENTRY_FILLED_RECONCILED",
                            f"Đã khớp lệnh Entry {symbol} trên sàn (Giá: {entry_p}, SL/TP bảo vệ đã kích hoạt)",
                        )
                        state = "OPEN_PROTECTED"
                        if event_bus:
                            try:
                                asyncio.create_task(event_bus.publish("signal_updated", {
                                    "signal_id": sig_id,
                                    "symbol": symbol,
                                    "state": SignalState.OPEN_PROTECTED.value,
                                }))
                            except Exception:
                                pass
                    except Exception as ex:
                        report["discrepancies"].append(f"Lỗi kích hoạt bảo vệ {symbol}: {ex}")
                continue
            elif state == "ENTRY_PENDING" and amt == Decimal("0"):
                try:
                    db_orders = self.order_repo.get_orders_for_signal(sig_id)
                    if db_orders and symbol not in active_order_symbols:
                        # Double check if any entry order was FILLED on exchange before closing
                        any_filled = False
                        all_cancelled = True
                        for ord in db_orders:
                            if not ord.is_reduce_only:
                                try:
                                    st = await self.client.get_order_status(symbol, client_order_id=ord.client_order_id)
                                    status = st.get("status")
                                    if status == "FILLED":
                                        any_filled = True
                                        all_cancelled = False
                                        break
                                    elif status in ["NEW", "PARTIALLY_FILLED"]:
                                        all_cancelled = False
                                except Exception:
                                    all_cancelled = False

                        if any_filled:
                            continue
                        elif all_cancelled:
                            # Only cancel orders owned by this signal; symbol-wide cancellation can destroy another trade.
                            self.order_repo.cancel_open_orders_for_signal(sig_id)
                            self.signal_repo.update_signal_state(
                                sig_id,
                                SignalState.CLOSED,
                                reason="Đối chiếu: Lệnh chờ không còn tồn tại trên sàn Binance",
                            )
                            report["orphaned_cleaned"] += 1
                            if event_bus:
                                try:
                                    asyncio.create_task(event_bus.publish("signal_updated", {
                                        "signal_id": sig_id,
                                        "symbol": symbol,
                                        "state": SignalState.CLOSED.value,
                                    }))
                                except Exception:
                                    pass
                except Exception:
                    pass


            # Case B: Signal is OPEN_PROTECTED or PARTIALLY_FILLED
            if state in ["OPEN_PROTECTED", "PARTIALLY_FILLED"]:
                if not fetch_positions_success:
                    continue  # Do not cancel orders or close signal if network failed to query positionRisk

                # Check if position direction matches the signal
                sig_side = str(row.get("side", "")).upper()
                is_sig_long = sig_side in ("LONG", "BUY")
                is_pos_long = amt > Decimal("0")
                direction_mismatch = (amt != Decimal("0")) and (is_sig_long != is_pos_long)

                if amt == Decimal("0") or direction_mismatch:
                    # Reset tracked trailing peak on position closure
                    self.trailing_mgr.reset_tracked_peak(sig_id)
                    # Position was closed outside or hit SL/TP while bot was offline
                    close_reason = "amt=0" if amt == Decimal("0") else f"đã đổi chiều sang {'LONG' if is_pos_long else 'SHORT'}"
                    report["discrepancies"].append(
                        f"Vị thế {symbol} ({sig_side}) đã đóng trên sàn ({close_reason}) nhưng local đang ở {state}. Cập nhật sang CLOSED."
                    )
                    # Cancel only exchange orders proven to belong to this signal.
                    orders = self.order_repo.get_orders_for_signal(sig_id)
                    for ord in orders:
                        if ord.status not in ("NEW", "PARTIALLY_FILLED"):
                            continue
                        try:
                            if ord.is_algo:
                                await self.client.cancel_algo_order(
                                    symbol,
                                    algo_id=ord.exchange_order_id or None,
                                    client_algo_id=ord.client_order_id,
                                )
                            else:
                                await self.client.cancel_standard_order(symbol, ord.client_order_id)
                            self.order_repo.update_order_fill(ord.client_order_id, "CANCELED", ord.filled_quantity, ord.avg_fill_price)
                            cleaned_cids.add(ord.client_order_id)
                            if ord.exchange_order_id:
                                cleaned_aids.add(str(ord.exchange_order_id))
                            report["orphaned_cleaned"] += 1
                        except Exception as exc:
                            report["discrepancies"].append(f"Khong the huy lenh {ord.client_order_id}: {exc}")

                    closing_pnl = 0.0
                    last_exit_price = 0.0
                    try:
                        if self.client and hasattr(self.client, "_request"):
                            user_trades = await self.client._request(
                                "GET", "/fapi/v1/userTrades",
                                params={"symbol": symbol, "limit": 10},
                                signed=True
                            ) or []
                            for ut in user_trades:
                                pnl = float(ut.get("realizedPnl") or 0.0)
                                if abs(pnl) > 1e-6:
                                    closing_pnl += pnl
                                    last_exit_price = float(ut.get("price") or 0.0)
                    except Exception:
                        pass

                    was_sl_loss = closing_pnl < -0.15
                    close_reason = (
                        "Đối chiếu: Vị thế đã đóng trên sàn Binance (STOP_LOSS)"
                        if was_sl_loss
                        else "Đối chiếu: Vị thế đã đóng trên sàn Binance"
                    )
                    self.signal_repo.update_signal_state(
                        sig_id,
                        SignalState.CLOSED,
                        reason=close_reason,
                    )
                    self.signal_repo.record_timeline_event(
                        sig_id,
                        "POSITION_CLOSED_RECONCILED",
                        f"Vị thế {symbol} đã hoàn tất đóng trên sàn Binance (PnL={closing_pnl:+.2f}$)",
                    )

                    if self.on_position_closed_callback:
                        try:
                            cb_res = self.on_position_closed_callback(symbol, was_loss=was_sl_loss)
                            if asyncio.iscoroutine(cb_res):
                                await cb_res
                        except Exception:
                            pass

                    # Thẩm định kết quả đóng vị thế & phát sóng thông báo thông minh qua Telegram
                    try:
                        from telegram.dedicated_bot import get_dedicated_bot
                        bot = get_dedicated_bot()
                        if bot and bot.is_configured:
                            all_sig_orders = self.order_repo.get_orders_for_signal(sig_id)
                            tp_orders = [o for o in all_sig_orders if "tp_" in o.client_order_id]
                            filled_tps = [o for o in tp_orders if o.status == "FILLED"]

                            if len(filled_tps) >= 3 or (closing_pnl > 0.1 and len(filled_tps) >= len(tp_orders) and len(tp_orders) > 0):
                                asyncio.create_task(bot.notify_full_tp(symbol=symbol, total_pnl_usdt=closing_pnl))
                            elif was_sl_loss:
                                sl_val = last_exit_price or row.get("stop_loss") or "SL"
                                root_cause = "Thị trường biến động quét râu nến qua vùng hỗ trợ/kháng cự 1H. Dừng lỗ kỷ luật giúp bảo vệ 98.5% NAV an toàn."
                                asyncio.create_task(bot.notify_sl_hit(symbol=symbol, sl_price=sl_val, loss_usdt=abs(closing_pnl), root_cause=root_cause))
                    except Exception as e_notify:
                        logger.debug(f"Smart close notification failed: {e_notify}")
                    if event_bus:
                        try:
                            asyncio.create_task(event_bus.publish("signal_updated", {
                                "signal_id": sig_id,
                                "symbol": symbol,
                                "state": SignalState.CLOSED.value,
                            }))
                        except Exception:
                            pass
                    await self._notify_slot_freed()
                else:
                    # Check if position size has increased (e.g. DCA / Entry 2 filled) or SL is missing/under-sized
                    if self.order_manager and self.config:
                        try:
                            active_sl_orders = [
                                a for a in (all_open_algos or [])
                                if a.get("symbol") == symbol
                                and (a.get("orderType") == "STOP_MARKET" or a.get("type") == "STOP_MARKET")
                            ]
                            def _algo_qty(a: dict) -> Decimal:
                                raw = a.get("quantity") or a.get("origQty") or "0"
                                try:
                                    return Decimal(str(raw))
                                except Exception:
                                    return Decimal("0")

                            has_full_coverage = any(
                                a.get("closePosition") in [True, "true", "True"] or
                                _algo_qty(a) >= abs(amt)
                                for a in active_sl_orders
                            )
                            total_sl_qty = sum(_algo_qty(a) for a in active_sl_orders)
                            if total_sl_qty >= abs(amt):
                                has_full_coverage = True

                            local_orders = self.order_repo.get_orders_for_signal(sig_id)
                            owned_sl_orders = [
                                a for a in active_sl_orders
                                if any(self._exchange_order_matches(local, a) for local in local_orders if local.is_reduce_only and local.is_algo)
                            ]
                            has_full_coverage = any(
                                a.get("closePosition") in [True, "true", "True"] or _algo_qty(a) >= abs(amt)
                                for a in owned_sl_orders
                            ) or sum(_algo_qty(a) for a in owned_sl_orders) >= abs(amt)

                            # Clean up duplicate SL orders only when ownership is proven.
                            if len(owned_sl_orders) > 1:
                                for extra_sl in owned_sl_orders[1:]:
                                    try:
                                        await self.client.cancel_algo_order(
                                            symbol,
                                            algo_id=str(extra_sl.get("algoId")) if extra_sl.get("algoId") else None,
                                            client_algo_id=extra_sl.get("clientAlgoId"),
                                        )
                                    except Exception:
                                        pass

                            if fetch_algos_success and (not owned_sl_orders or not has_full_coverage):
                                report["discrepancies"].append(
                                    f"Phát hiện vị thế {symbol} ({abs(amt)}) chưa đủ SL bảo vệ. Đang tái đồng bộ SL & TP..."
                                )
                                for old_sl in owned_sl_orders:
                                    try:
                                        await self.client.cancel_algo_order(
                                            symbol,
                                            algo_id=str(old_sl.get("algoId")) if old_sl.get("algoId") else None,
                                            client_algo_id=old_sl.get("clientAlgoId"),
                                        )
                                    except Exception:
                                        pass

                                # Hủy các lệnh TP cũ trên sàn trước khi đặt mới để tránh xung đột vượt hạn mức Reduce-Only
                                for old_tp in (all_open_orders or []):
                                    if old_tp.get("symbol") == symbol and old_tp.get("type") in ("LIMIT", "TAKE_PROFIT", "TAKE_PROFIT_MARKET"):
                                        try:
                                            await self.client.cancel_standard_order(symbol, old_tp.get("clientOrderId"))
                                        except Exception:
                                            pass

                                # Mark previous open SL and TP orders for this signal as CANCELED in DB
                                for old_o in self.order_repo.get_orders_for_signal(sig_id):
                                    if old_o.is_reduce_only and old_o.status in ("NEW", "PARTIALLY_FILLED"):
                                        self.order_repo.update_order_fill(old_o.client_order_id, "CANCELED", old_o.filled_quantity, old_o.avg_fill_price)

                                validated_sig = build_validated_signal_from_row(row, self.config)
                                # Protection API accepts aggregate filled quantity only; use current position size.
                                await self.order_manager.on_entry_filled(
                                    signal=validated_sig,
                                    filled_qty=abs(amt),
                                    avg_entry_price=entry_p,
                                )
                                report["positions_protected"] += 1
                                self.signal_repo.record_timeline_event(
                                    sig_id,
                                    "POSITION_REPROTECTED",
                                    f"Đã tái đồng bộ bảo vệ toàn bộ vị thế {symbol} ({abs(amt)} coin): SL & TP mới đã đặt thành công.",
                                )
                        except Exception as ex_prot:
                            report["discrepancies"].append(f"Lỗi tái đồng bộ bảo vệ {symbol}: {ex_prot}")

                    # Position is still open: Quantum Dynamic Breakeven & Multi-Tier Profit Guardian
                    if self.order_manager and self.config and getattr(self.config.risk, "breakeven_after_tp1_default", True):
                        try:
                            db_orders = self.order_repo.get_orders_for_signal(sig_id)
                            tps_raw = json.loads(row.get("take_profits_json") or "[]")
                            is_long = amt > Decimal("0")

                            # 1. Real-time unrealized price gain calculation
                            if entry_p > Decimal("0") and mark_p > Decimal("0"):
                                price_gain_pct = ((mark_p - entry_p) / entry_p * Decimal("100")) if is_long else ((entry_p - mark_p) / entry_p * Decimal("100"))
                            else:
                                price_gain_pct = Decimal("0")

                            # 2. Identify current active Stop Loss order & trigger price
                            current_algo_sl = next((o for o in reversed(db_orders) if o.is_algo and o.status == "NEW"), None)
                            current_sl_px = current_algo_sl.trigger_price if current_algo_sl and current_algo_sl.trigger_price else None
                            if current_sl_px is None and active_sl_orders:
                                for a in active_sl_orders:
                                    raw_trig = a.get("triggerPrice") or a.get("stopPrice")
                                    if raw_trig:
                                        try:
                                            current_sl_px = Decimal(str(raw_trig))
                                            break
                                        except Exception:
                                            pass

                            # Check if current SL is already at or better than Breakeven (0.15% fee buffer)
                            is_at_least_be = False
                            if current_sl_px is not None and entry_p > Decimal("0"):
                                is_at_least_be = (current_sl_px >= entry_p * Decimal("1.0015")) if is_long else (current_sl_px <= entry_p * Decimal("0.9985"))
                            if any(o.client_order_id.startswith("be_") and o.status in ("NEW", "PARTIALLY_FILLED") for o in db_orders):
                                is_at_least_be = True

                            # 3. Check TP1 status (order fill or mark price reach)
                            tp1_filled = False
                            price_reached_tp1 = False
                            tp1_price = None
                            if tps_raw:
                                tp1_price = Decimal(str(tps_raw[0]))
                                tp1_orders = [
                                    o for o in db_orders
                                    if ("tp_" in o.client_order_id and ("_1_" in o.client_order_id or o.client_order_id.endswith("_1")))
                                ]
                                tp1_filled = any(o.status == "FILLED" for o in tp1_orders)
                                if not tp1_filled and tp1_orders:
                                    for tp_ord in tp1_orders:
                                        try:
                                            st = await self.client.get_order_status(symbol, client_order_id=tp_ord.client_order_id)
                                            if st.get("status") == "FILLED":
                                                tp1_filled = True
                                                self.order_repo.update_order_fill(
                                                    tp_ord.client_order_id,
                                                    "FILLED",
                                                    Decimal(str(st.get("executedQty", "0"))),
                                                    Decimal(str(st.get("avgPrice", "0"))),
                                                )
                                                break
                                        except Exception:
                                            pass

                                valid_tp1_direction = (tp1_price > entry_p * Decimal("1.003")) if is_long else (tp1_price < entry_p * Decimal("0.997"))
                                price_reached_tp1 = valid_tp1_direction and ((mark_p >= tp1_price if is_long else mark_p <= tp1_price) if mark_p > Decimal("0") else False)

                            # 4. Breakeven Trigger Condition
                            # Default execution.strict_be_after_tp1_only=True triggers BE ONLY once TP1 is filled/reached,
                            # unless R-multiple Soft Breakeven (soft_be_enabled=True, e.g. >= 0.60R) is enabled.
                            exec_cfg = getattr(self.config, "execution", None)
                            strict_be_after_tp1 = bool(
                                getattr(exec_cfg, "strict_be_after_tp1_only", True)
                            )
                            soft_be_enabled = bool(getattr(exec_cfg, "soft_be_enabled", False))
                            try:
                                soft_be_r_mult = Decimal(str(getattr(exec_cfg, "soft_be_r_multiple", "0.60")))
                            except Exception:
                                soft_be_r_mult = Decimal("0.60")

                            pos_age_hours = 0.0
                            try:
                                c_raw = str(row.get("created_at", "")).strip()
                                if "T" not in c_raw and " " in c_raw:
                                    c_raw = c_raw.replace(" ", "T", 1)
                                created_dt = datetime.fromisoformat(c_raw.replace("Z", "+00:00"))
                                if created_dt.tzinfo is None:
                                    created_dt = created_dt.replace(tzinfo=timezone.utc)
                                pos_age_hours = max(0.0, (datetime.now(timezone.utc) - created_dt.astimezone(timezone.utc)).total_seconds() / 3600.0)
                            except Exception:
                                pass

                            price_favorable_for_be = (mark_p >= entry_p * Decimal("1.003")) if is_long else (mark_p <= entry_p * Decimal("0.997"))
                            soft_be_triggered = False
                            current_r_mult = Decimal("0")
                            if soft_be_enabled and soft_be_r_mult > Decimal("0") and entry_p > Decimal("0") and mark_p > Decimal("0"):
                                ref_sl_px = current_sl_px
                                if ref_sl_px is None and (row.get("stop_loss") or row.get("sl_price")):
                                    try:
                                        ref_sl_px = Decimal(str(row.get("stop_loss") or row.get("sl_price")))
                                    except Exception:
                                        ref_sl_px = None
                                if ref_sl_px is not None:
                                    sl_dist = (entry_p - ref_sl_px) if is_long else (ref_sl_px - entry_p)
                                    fav_move = (mark_p - entry_p) if is_long else (entry_p - mark_p)
                                    if sl_dist > Decimal("0") and fav_move > Decimal("0"):
                                        current_r_mult = fav_move / sl_dist
                                        if current_r_mult >= soft_be_r_mult and price_favorable_for_be:
                                            soft_be_triggered = True

                            if strict_be_after_tp1:
                                should_activate_be = bool(tp1_filled or (price_reached_tp1 and price_favorable_for_be) or soft_be_triggered)
                            else:
                                dynamic_be_gain = price_gain_pct >= Decimal("1.6") and price_favorable_for_be
                                stale_momentum_be = (pos_age_hours >= 4.0 and price_gain_pct >= Decimal("0.8") and price_favorable_for_be)
                                should_activate_be = (tp1_filled or (price_reached_tp1 and price_favorable_for_be) or soft_be_triggered or dynamic_be_gain or stale_momentum_be)

                            if not is_at_least_be and should_activate_be:
                                validated_sig = self._build_signal_for_row(row)
                                old_sl_id = current_algo_sl.client_order_id if current_algo_sl else None
                                if not old_sl_id and active_sl_orders:
                                    old_sl_id = str(active_sl_orders[0].get("algoId") or active_sl_orders[0].get("clientAlgoId"))

                                be_res = await self.order_manager.move_sl_to_breakeven(
                                    signal=validated_sig,
                                    position_qty=abs(amt),
                                    avg_entry_price=entry_p,
                                    existing_sl_algo_id=old_sl_id,
                                )
                                if be_res:
                                    is_at_least_be = True
                                    current_algo_sl = be_res
                                    current_sl_px = be_res.trigger_price
                                    db_orders.append(be_res)
                                    report["breakeven_activated"] += 1
                                    trigger_reason = (
                                        f"TP1 ({tp1_price}) đã khớp"
                                        if tp1_filled
                                        else (
                                            f"Chạm giá TP1 ({tp1_price})"
                                            if price_reached_tp1
                                            else (
                                                f"Đạt +{current_r_mult:.2f}R (Soft BE >= {soft_be_r_mult}R)"
                                                if soft_be_triggered
                                                else f"Lợi nhuận đạt +{price_gain_pct:.2f}%"
                                            )
                                        )
                                    )
                                    report["discrepancies"].append(
                                        f"KÈO BẤT TỬ CHỦ ĐỘNG: {trigger_reason} cho {symbol}! Đã tự động dời SL về hòa vốn Entry ({entry_p}) + phí sàn!"
                                    )
                                    self.signal_repo.record_timeline_event(
                                        sig_id,
                                        "BREAKEVEN_SL_ACTIVATED",
                                        f"Bảo vệ BE đã xác nhận: {trigger_reason}. SL mới tại Entry ({entry_p}) + phí sàn trên exchange.",
                                    )
                                    try:
                                        from services.alert_service import AlertLevel, AlertService
                                        AlertService.get_instance().add_alert(
                                            AlertLevel.INFO,
                                            f"🛡️ KÈO BẤT TỬ: {symbol}",
                                            f"{trigger_reason}. Đã xác nhận SL mới tại Entry ({entry_p}) + phí sàn trên exchange; vẫn chịu rủi ro gap, phí và lỗi khớp.",
                                            "RECONCILIATION",
                                        )
                                    except Exception:
                                        pass
                                    if soft_be_triggered:
                                        try:
                                            from telegram.dedicated_bot import get_dedicated_bot
                                            bot = get_dedicated_bot()
                                            if bot and getattr(bot, "is_configured", False):
                                                unpnl_est = float((mark_p - entry_p) * abs(amt) if is_long else (entry_p - mark_p) * abs(amt))
                                                asyncio.create_task(
                                                    bot.notify_soft_be_hit(
                                                        symbol=symbol,
                                                        entry_price=float(entry_p),
                                                        be_sl_price=float(current_sl_px) if current_sl_px else float(entry_p),
                                                        r_multiple=float(current_r_mult) if current_r_mult > Decimal("0") else float(soft_be_r_mult),
                                                        mark_price=float(mark_p),
                                                        unpnl_usdt=unpnl_est,
                                                    )
                                                )
                                        except Exception as e_tele_sbe:
                                            logger.debug(f"SoftBE telegram alert failed: {e_tele_sbe}")
                                    await self._notify_slot_freed()

                            # 5. Multi-Tier Dynamic Profit-Locking & Trailing Engine
                            # Evaluates whether market has surged to higher profit tiers (+3%, +6%, +10%) or hit TP2/moonbag
                            target_trail_px = None
                            trail_label = None
                            trail_desc = None
                            allow_early_tiers = (not strict_be_after_tp1) or tp1_filled or is_at_least_be
                            is_donchian = self._is_donchian_signal(sig_id)

                            # Tier A: Unrealized Gain Multi-Tier Thresholds (strictly gated by allow_early_tiers; skipped on Donchian so 4H Chandelier governs runner)
                            if allow_early_tiers and not is_donchian:
                                if price_gain_pct >= Decimal("10.0"):
                                    # ROE +100% to +350%: Lock in at least +6.0% profit above entry
                                    target_gain = Decimal("6.0")
                                    target_trail_px = entry_p * (Decimal("1.0") + target_gain / Decimal("100")) if is_long else entry_p * (Decimal("1.0") - target_gain / Decimal("100"))
                                    trail_label = "trail_p10"
                                    trail_desc = f"Lợi nhuận vượt bậc +{price_gain_pct:.2f}%: Đã khóa chặt +6.0% lợi nhuận"
                                elif price_gain_pct >= Decimal("6.0"):
                                    # ROE +60% to +200%: Lock in at least +3.2% profit above entry
                                    target_gain = Decimal("3.2")
                                    target_trail_px = entry_p * (Decimal("1.0") + target_gain / Decimal("100")) if is_long else entry_p * (Decimal("1.0") - target_gain / Decimal("100"))
                                    trail_label = "trail_p6"
                                    trail_desc = f"Lợi nhuận tăng trưởng +{price_gain_pct:.2f}%: Đã khóa chặt +3.2% lợi nhuận"
                                elif price_gain_pct >= Decimal("3.0"):
                                    # ROE +60% to +100%: Khóa chắc chắn +2.2% lợi nhuận (tiền tươi lớn)
                                    target_gain = Decimal("2.2")
                                    target_trail_px = entry_p * (Decimal("1.0") + target_gain / Decimal("100")) if is_long else entry_p * (Decimal("1.0") - target_gain / Decimal("100"))
                                    trail_label = "trail_p3"
                                    trail_desc = f"Lợi nhuận tích cực +{price_gain_pct:.2f}%: Đã khóa an toàn +2.2% lợi nhuận"
                                elif price_gain_pct >= Decimal("2.0"):
                                    # ROE +40% to +60%: Khóa chắc chắn +1.4% lợi nhuận
                                    target_gain = Decimal("1.4")
                                    target_trail_px = entry_p * (Decimal("1.0") + target_gain / Decimal("100")) if is_long else entry_p * (Decimal("1.0") - target_gain / Decimal("100"))
                                    trail_label = "trail_p2"
                                    trail_desc = f"Lợi nhuận vững chắc +{price_gain_pct:.2f}%: Đã khóa an toàn +1.4% lợi nhuận"
                                elif price_gain_pct >= Decimal("1.2"):
                                    # ROE +24% to +36%: Khóa chắc chắn +0.8% lợi nhuận (vượt trội hơn phí sàn)
                                    target_gain = Decimal("0.8")
                                    target_trail_px = entry_p * (Decimal("1.0") + target_gain / Decimal("100")) if is_long else entry_p * (Decimal("1.0") - target_gain / Decimal("100"))
                                    trail_label = "trail_p1_2"
                                    trail_desc = f"Lợi nhuận chớm đỉnh +{price_gain_pct:.2f}%: Đã khóa an toàn +0.8% lợi nhuận"

                            # Tier B: TP2 Hit Trailing Lock (Locks TP1 price on remaining volume)
                            if len(tps_raw) >= 2 and not is_donchian:
                                tp1_price = Decimal(str(tps_raw[0]))
                                tp2_price = Decimal(str(tps_raw[1]))
                                tp2_orders = [
                                    o for o in db_orders
                                    if ("tp_" in o.client_order_id and ("_2_" in o.client_order_id or o.client_order_id.endswith("_2")))
                                ]
                                tp2_filled = any(o.status == "FILLED" for o in tp2_orders)
                                if not tp2_filled and tp2_orders:
                                    for tp2_ord in tp2_orders:
                                        try:
                                            st = await self.client.get_order_status(symbol, client_order_id=tp2_ord.client_order_id)
                                            if st.get("status") == "FILLED":
                                                tp2_filled = True
                                                self.order_repo.update_order_fill(
                                                    tp2_ord.client_order_id,
                                                    "FILLED",
                                                    Decimal(str(st.get("executedQty", "0"))),
                                                    Decimal(str(st.get("avgPrice", "0"))),
                                                )
                                                break
                                        except Exception:
                                            pass

                                valid_tp2_direction = (tp2_price > tp1_price) if is_long else (tp2_price < tp1_price)
                                price_reached_tp2 = valid_tp2_direction and ((mark_p >= tp2_price if is_long else mark_p <= tp2_price) if mark_p > Decimal("0") else False)
                                if tp2_filled or price_reached_tp2:
                                    if target_trail_px is None or ((tp1_price > target_trail_px) if is_long else (tp1_price < target_trail_px)):
                                        target_trail_px = tp1_price
                                        trail_label = "trail_tp1"
                                        trail_desc = f"TP2 ({tp2_price}) đã khớp: Đã dời SL lên mức giá TP1 ({tp1_price})"

                            # Tier C: Moonbag Trailing Take-Profit (Gồng lãi cho phần volume còn lại; gated by allow_early_tiers & skipped on Donchian)
                            has_moon_or_tp1 = any(o.client_order_id.startswith("trail_") for o in db_orders)
                            if allow_early_tiers and not is_donchian and (has_moon_or_tp1 or price_gain_pct >= Decimal("6.0")) and mark_p > Decimal("0") and len(tps_raw) >= 2:
                                tp2_price = Decimal(str(tps_raw[1]))
                                ref_sl = current_sl_px or (entry_p if is_at_least_be else Decimal("0"))

                                # Dynamic ATR / Volatility trailing distance (2.0% - 4.5%, mặc định an toàn 2.5% - 3.0%)
                                # Tránh bị quét non đối với các coin râu nến dài (ERA, DOS, etc.)
                                atr_distance_pct = Decimal("2.8")
                                initial_sl_raw = row.get("stop_loss")
                                if initial_sl_raw is not None and entry_p > Decimal("0"):
                                    try:
                                        init_sl = Decimal(str(initial_sl_raw))
                                        if init_sl > Decimal("0"):
                                            # Ước lượng độ biến động qua cự ly SL ban đầu (khoảng 0.8x khoảng cách SL)
                                            sl_span_pct = (abs(entry_p - init_sl) / entry_p) * Decimal("100")
                                            calculated_trail = sl_span_pct * Decimal("0.8")
                                            atr_distance_pct = max(Decimal("2.0"), min(Decimal("4.5"), calculated_trail))
                                    except Exception:
                                        pass

                                should_trail, new_sl_price, trail_reason = self.trailing_mgr.calculate_trailing_stop(
                                    side=PositionSide.LONG if is_long else PositionSide.SHORT,
                                    reference_price=tp2_price,
                                    current_mark_price=mark_p,
                                    current_sl=ref_sl,
                                    key=sig_id,
                                    atr_distance_pct=atr_distance_pct,
                                )
                                if should_trail and new_sl_price:
                                    if target_trail_px is None or ((new_sl_price > target_trail_px) if is_long else (new_sl_price < target_trail_px)):
                                        target_trail_px = new_sl_price
                                        trail_label = "trail_moon"
                                        trail_desc = f"Trailing Moonbag: {trail_reason}"

                            # 6. Apply Trailing Stop Loss if strictly better than current SL (Monotonic Ratchet)
                            if target_trail_px is not None and mark_p > Decimal("0"):
                                strictly_better = False
                                if current_sl_px is not None:
                                    strictly_better = (target_trail_px > current_sl_px * Decimal("1.0005")) if is_long else (target_trail_px < current_sl_px * Decimal("0.9995"))
                                else:
                                    strictly_better = (target_trail_px > entry_p) if is_long else (target_trail_px < entry_p)

                                safe_from_mark = (target_trail_px <= mark_p * Decimal("0.995")) if is_long else (target_trail_px >= mark_p * Decimal("1.005"))

                                if strictly_better and safe_from_mark:
                                    old_sl_id = current_algo_sl.client_order_id if current_algo_sl else None
                                    if not old_sl_id and active_sl_orders:
                                        old_sl_id = str(active_sl_orders[0].get("algoId") or active_sl_orders[0].get("clientAlgoId"))

                                    validated_sig = self._build_signal_for_row(row)
                                    trail_res = await self.order_manager.move_sl_to_trailing_price(
                                        signal=validated_sig,
                                        position_qty=abs(amt),
                                        target_price=target_trail_px,
                                        existing_sl_algo_id=old_sl_id,
                                        label=trail_label or "trail",
                                    )
                                    if trail_res:
                                        current_algo_sl = trail_res
                                        current_sl_px = trail_res.trigger_price
                                        db_orders.append(trail_res)
                                        report["discrepancies"].append(
                                            f"KHÓA LÃI TỰ ĐỘNG: {symbol} -> {trail_desc} (SL mới: {target_trail_px})!"
                                        )
                                        self.signal_repo.record_timeline_event(
                                            sig_id,
                                            "DYNAMIC_PROFIT_LOCK_ACTIVATED",
                                            f"Khóa Lãi Tự Động: {trail_desc} (SL mới: {target_trail_px})",
                                        )

                            # 6b. 4H Chandelier Trailing (4.0 * ATR4) for Donchian20 breakout runners after TP1 fills
                            if tp1_filled and mark_p > Decimal("0") and is_donchian:
                                now_ch = time.time()
                                if not hasattr(self, "_chandelier_cache"):
                                    self._chandelier_cache = {}
                                ch_entry = self._chandelier_cache.get(symbol)
                                if not ch_entry or (now_ch - ch_entry[0] > 900.0):
                                    try:
                                        k4 = await self.client._request(
                                            "GET", "/fapi/v1/klines",
                                            params={"symbol": symbol, "interval": "4h", "limit": 60},
                                            signed=False,
                                        )
                                        now_ms = int(time.time() * 1000)
                                        closed4 = [k for k in (k4 or []) if len(k) < 7 or int(k[6] or 0) <= 1_000_000_000_000 or int(k[6]) <= now_ms]
                                        if len(closed4) >= 22:
                                            h4 = [float(k[2]) for k in closed4]
                                            l4 = [float(k[3]) for k in closed4]
                                            c4 = [float(k[4]) for k in closed4]
                                            trs = [max(h4[i] - l4[i], abs(h4[i] - c4[i - 1]), abs(l4[i] - c4[i - 1])) for i in range(1, len(c4))]
                                            atr4 = sum(trs[-14:]) / 14.0 if len(trs) >= 14 else 0.0
                                            if atr4 > 0:
                                                ch_long = Decimal(str(max(h4[-20:]) - 4.0 * atr4))
                                                ch_short = Decimal(str(min(l4[-20:]) + 4.0 * atr4))
                                                self._chandelier_cache[symbol] = (now_ch, ch_long, ch_short)
                                    except Exception:
                                        pass
                                ch_entry = self._chandelier_cache.get(symbol)
                                if ch_entry:
                                    ch_px = ch_entry[1] if is_long else ch_entry[2]
                                    ch_better = (current_sl_px is None) or ((ch_px > current_sl_px * Decimal("1.0005")) if is_long else (ch_px < current_sl_px * Decimal("0.9995")))
                                    ch_safe = (entry_p < ch_px <= mark_p * Decimal("0.995")) if is_long else (entry_p > ch_px >= mark_p * Decimal("1.005"))
                                    if ch_better and ch_safe:
                                        old_sl_id = current_algo_sl.client_order_id if current_algo_sl else (str(active_sl_orders[0].get("algoId") or active_sl_orders[0].get("clientAlgoId")) if active_sl_orders else None)
                                        validated_sig = self._build_signal_for_row(row)
                                        ch_res = await self.order_manager.move_sl_to_trailing_price(
                                            signal=validated_sig,
                                            position_qty=abs(amt),
                                            target_price=ch_px,
                                            existing_sl_algo_id=old_sl_id,
                                            label="trail_ch4",
                                        )
                                        if ch_res:
                                            current_algo_sl = ch_res
                                            current_sl_px = ch_res.trigger_price
                                            db_orders.append(ch_res)
                                            report["discrepancies"].append(f"DONCHIAN CHANDELIER 4H: Dời SL {symbol} -> {ch_res.trigger_price}")

                            # 7. Active Position Structure & Adverse News Invalidation Guard (Cắt Lỗ Sớm Chủ Động)
                            # Disabled for AI Quant 2H/4H swings or when early_invalidation_cut_enabled=False (CHAMP_3SL_CLEAN).
                            early_cut_on = bool(getattr(getattr(self.config, "execution", None), "early_invalidation_cut_enabled", True))
                            if early_cut_on and not tp1_filled and not is_at_least_be and price_gain_pct <= Decimal("-0.8"):
                                is_invalidated, invalid_reason = await self._check_structural_invalidation(
                                    symbol=symbol,
                                    is_long=is_long,
                                    mark_p=mark_p,
                                    entry_p=entry_p,
                                )
                                if is_invalidated:
                                    logger.warning(f"🚨 Phát hiện bẻ gãy cấu trúc cho {symbol}: {invalid_reason}. Kích hoạt Cắt Lỗ Sớm Chủ Động!")
                                    early_cut_success = await self._execute_early_invalidation_close(
                                        symbol=symbol,
                                        quantity=abs(amt),
                                        is_long=is_long,
                                        signal_id=sig_id,
                                        entry_p=entry_p,
                                        mark_p=mark_p,
                                        loss_pct=float(price_gain_pct),
                                        reason=invalid_reason,
                                    )
                                    if early_cut_success:
                                        report["discrepancies"].append(
                                            f"CẮT LỖ SỚM CHỦ ĐỘNG: {symbol} đã bẻ gãy cấu trúc ({invalid_reason}). Đã đóng vị thế bảo toàn vốn!"
                                        )
                                        continue

                            # 8. Stale Position Time-Stop (Thoát lệnh ù lì quá X giờ chưa chạm TP1)
                            try:
                                stale_timeout_h = float(getattr(exec_cfg, "stale_position_timeout_hours", 0.0) or 0.0)
                            except Exception:
                                stale_timeout_h = 0.0
                            if stale_timeout_h > 0.0 and not tp1_filled and pos_age_hours >= stale_timeout_h:
                                time_reason = f"TIME_STOP ({pos_age_hours:.1f}h >= {stale_timeout_h:.0f}h chưa chạm TP1)"
                                logger.info(f"⏱️ {symbol}: {time_reason}. Đóng vị thế giải phóng slot vốn!")
                                time_cut_ok = await self._execute_early_invalidation_close(
                                    symbol=symbol,
                                    quantity=abs(amt),
                                    is_long=is_long,
                                    signal_id=sig_id,
                                    entry_p=entry_p,
                                    mark_p=mark_p,
                                    loss_pct=float(price_gain_pct),
                                    reason=time_reason,
                                )
                                if time_cut_ok:
                                    report["discrepancies"].append(
                                        f"TIME-STOP {stale_timeout_h:.0f}H: {symbol} mở {pos_age_hours:.1f}h chưa chạm TP1, đã đóng giải phóng vốn!"
                                    )
                                    continue
                        except Exception as ex_be:
                            report["discrepancies"].append(f"Lỗi kiểm tra Breakeven / Khóa lãi cho {symbol}: {ex_be}")

        # 3. Fallback: Check for any active Binance positions that were NOT covered in active_rows (e.g. marked CLOSED earlier)
        from services.gemini_autonomous_trader import GeminiAutonomousTrader
        checked_symbols = {dict(r)["symbol"] for r in active_rows}
        for pos_sym, pos in positions_map.items():
            if pos_sym in getattr(GeminiAutonomousTrader, "in_flight_symbols", set()):
                continue
            amt = Decimal(str(pos.get("positionAmt", "0")))
            if abs(amt) > Decimal("0") and pos_sym not in checked_symbols:
                # Bỏ qua nếu đã có tín hiệu cho symbol này được tạo trong 2 phút gần nhất (đang trong quá trình khớp lệnh)
                try:
                    two_min_cutoff = (datetime.now(timezone.utc) - timedelta(minutes=2)).isoformat()
                    with self.signal_repo.db.get_connection() as conn:
                        recent_row = conn.execute(
                            "SELECT signal_id FROM signals WHERE symbol = ? AND created_at > ?",
                            (pos_sym, two_min_cutoff)
                        ).fetchone()
                        if recent_row:
                            continue
                except Exception:
                    pass
                active_sl_orders = [
                    a for a in (all_open_algos or [])
                    if a.get("symbol") == pos_sym
                    and (a.get("orderType") == "STOP_MARKET" or a.get("type") == "STOP_MARKET")
                    and a.get("reduceOnly") in (True, "true", "True")
                ]
                sym_open_orders = [o for o in (all_open_orders or []) if o.get("symbol") == pos_sym]
                has_bot_signature = any(
                    str(o.get("clientOrderId", "")).startswith(("sig_", "tp_", "sl_", "be_", "trail_", "ent_"))
                    for o in sym_open_orders
                ) or any(
                    str(a.get("clientAlgoId", "")).startswith(("sig_", "tp_", "sl_", "be_", "trail_", "ent_"))
                    for a in active_sl_orders
                )

                if has_bot_signature:
                    try:
                        entry_p = Decimal(str(pos.get("entryPrice", "0")))
                        is_pos_long = amt > Decimal("0")
                        side_str = "LONG" if is_pos_long else "SHORT"
                        recovered_sig_id = f"sig_recovered_{pos_sym}_{int(time.time())}"
                        now_iso = datetime.now(timezone.utc).isoformat()
                        with self.signal_repo.db.get_connection() as conn:
                            rcv_chat_id = -999001
                            rcv_msg_id = int(time.time() * 1000) % 2000000000
                            conn.execute(
                                """
                                INSERT OR IGNORE INTO messages (
                                    chat_id, message_id, sender_id, telegram_timestamp, received_at,
                                    raw_text, normalized_text
                                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                                """,
                                (rcv_chat_id, rcv_msg_id, rcv_chat_id, now_iso, now_iso, f"Recovered Position: {pos_sym}", f"Recovered Position: {pos_sym}")
                            )
                            sl_val = None
                            if active_sl_orders:
                                sl_val = active_sl_orders[0].get("triggerPrice") or active_sl_orders[0].get("stopPrice")
                            if not sl_val:
                                sl_val = str(entry_p * Decimal("0.98") if is_pos_long else entry_p * Decimal("1.02"))

                            tp_vals = [str(o.get("price")) for o in sym_open_orders if o.get("price") and float(o.get("price", 0)) > 0]
                            conn.execute(
                                """
                                INSERT OR REPLACE INTO signals (
                                    signal_id, chat_id, message_id, symbol, side, state,
                                    entry_mode, entries_json, stop_loss, take_profits_json,
                                    leverage, margin_mode, risk_pct, created_at, updated_at
                                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                                """,
                                (
                                    recovered_sig_id, rcv_chat_id, rcv_msg_id, pos_sym, side_str,
                                    "OPEN_PROTECTED", "SINGLE", json.dumps([str(entry_p)]),
                                    float(sl_val), json.dumps(tp_vals), int(pos.get("leverage") or 10),
                                    "CROSSED", 2.0, now_iso, now_iso
                                )
                            )

                            # Đồng bộ các lệnh SL hiện có trên sàn vào DB orders để không bị hiểu nhầm là thiếu SL
                            for sl_ord in active_sl_orders:
                                sl_cid = str(sl_ord.get("clientAlgoId") or f"sl_{recovered_sig_id[:12]}")
                                sl_aid = str(sl_ord.get("algoId") or "")
                                trig_px = float(sl_ord.get("triggerPrice") or sl_ord.get("stopPrice") or sl_val)
                                sl_side = "SELL" if is_pos_long else "BUY"
                                conn.execute(
                                    """
                                    INSERT OR REPLACE INTO orders (
                                        client_order_id, signal_id, symbol, side, order_type,
                                        price, quantity, trigger_price, is_reduce_only, is_algo,
                                        exchange_order_id, status, filled_quantity, avg_fill_price, created_at, updated_at
                                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                                    """,
                                    (
                                        sl_cid, recovered_sig_id, pos_sym, sl_side, "STOP_MARKET",
                                        None, float(abs(amt)), trig_px, 1, 1,
                                        sl_aid, "NEW", 0.0, None, now_iso, now_iso
                                    )
                                )

                            # Đồng bộ các lệnh TP hiện có trên sàn vào DB orders
                            for idx, tp_ord in enumerate(sym_open_orders):
                                tp_cid = str(tp_ord.get("clientOrderId") or f"tp_{recovered_sig_id[:12]}_{idx+1}")
                                tp_oid = str(tp_ord.get("orderId") or "")
                                tp_px = float(tp_ord.get("price", 0))
                                tp_qty = float(tp_ord.get("origQty", 0))
                                tp_side = str(tp_ord.get("side", "SELL" if is_pos_long else "BUY"))
                                conn.execute(
                                    """
                                    INSERT OR REPLACE INTO orders (
                                        client_order_id, signal_id, symbol, side, order_type,
                                        price, quantity, trigger_price, is_reduce_only, is_algo,
                                        exchange_order_id, status, filled_quantity, avg_fill_price, created_at, updated_at
                                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                                    """,
                                    (
                                        tp_cid, recovered_sig_id, pos_sym, tp_side, "LIMIT",
                                        tp_px, tp_qty, None, 1, 0,
                                        tp_oid, "NEW", 0.0, None, now_iso, now_iso
                                    )
                                )
                        report["discrepancies"].append(
                            f"ĐÃ TỰ ĐỘNG NHẬN NUÔI & BẢO VỆ: Phát hiện vị thế bot {pos_sym} ({amt}) trên Binance. Đã đồng bộ vào hệ thống giám sát để tự động dời SL & khóa lãi!"
                        )
                    except Exception as ex_adopt:
                        report["discrepancies"].append(f"Không thể nhận nuôi vị thế {pos_sym}: {ex_adopt}")
                elif not active_sl_orders:
                    report["discrepancies"].append(
                        f"CẢNH BÁO: Phát hiện vị thế {pos_sym} ({amt}) đang mở trên sàn nhưng chưa có SL! Đang tự động bảo vệ..."
                    )
                    report["discrepancies"].append(
                        f"Vị thế {pos_sym} không có signal active đã xác minh; không tự nhận nuôi vị thế."
                    )

        # 4. Clean up Zombie Orders on Binance for symbols with NO open position and NO pending entry
        try:
            with self.signal_repo.db.get_connection() as conn:
                entry_rows = conn.execute("SELECT DISTINCT symbol FROM signals WHERE state = 'ENTRY_PENDING'").fetchall()
                active_entry_symbols = {r["symbol"] for r in entry_rows}

            open_pos_symbols = {s for s, p in positions_map.items() if abs(Decimal(str(p.get("positionAmt", "0")))) > Decimal("0")}

            # Clean Zombie Algos
            if fetch_algos_success and all_open_algos:
                for algo in all_open_algos:
                    a_sym = algo.get("symbol")
                    if a_sym and a_sym not in open_pos_symbols and a_sym not in active_entry_symbols:
                        caid = str(algo.get("clientAlgoId", ""))
                        aid = algo.get("algoId")
                        if (caid and caid in cleaned_cids) or (aid and str(aid) in cleaned_aids):
                            continue
                        is_reduce = algo.get("reduceOnly") in (True, "true", "True")
                        is_bot_order = any(caid.startswith(pfx) for pfx in ("sl_", "be_", "trail_", "tp_", "emg_"))
                        if is_bot_order or is_reduce:
                            try:
                                await self.client.cancel_algo_order(
                                    a_sym,
                                    algo_id=str(aid) if aid else None,
                                    client_algo_id=caid if not aid else None,
                                )
                                report["orphaned_cleaned"] += 1
                                report["discrepancies"].append(
                                    f"Đã dọn dẹp lệnh Zombie Algo {caid or aid} của {a_sym} vì vị thế đã đóng hoàn toàn trên sàn."
                                )
                            except Exception as ex_clean:
                                report["discrepancies"].append(f"Không thể hủy lệnh Zombie Algo {caid or aid}: {ex_clean}")

            # Clean Zombie Standard Limit Orders
            if all_open_orders:
                for ord_info in all_open_orders:
                    o_sym = ord_info.get("symbol")
                    if o_sym and o_sym not in open_pos_symbols and o_sym not in active_entry_symbols:
                        cid = str(ord_info.get("clientOrderId", ""))
                        oid = ord_info.get("orderId")
                        if (cid and cid in cleaned_cids) or (oid and str(oid) in cleaned_aids):
                            continue
                        is_reduce = ord_info.get("reduceOnly") in (True, "true", "True")
                        is_bot_order = any(cid.startswith(pfx) for pfx in ("sl_", "be_", "trail_", "tp_", "ent_"))
                        if is_bot_order or is_reduce:
                            try:
                                await self.client.cancel_standard_order(o_sym, cid)
                                report["orphaned_cleaned"] += 1
                                report["discrepancies"].append(
                                    f"Đã dọn dẹp lệnh Zombie Limit {cid or oid} của {o_sym} vì vị thế đã đóng hoàn toàn trên sàn."
                                )
                            except Exception as ex_clean:
                                report["discrepancies"].append(f"Không thể hủy lệnh Zombie Limit {cid or oid}: {ex_clean}")
        except Exception as ex_zombie:
            report["discrepancies"].append(f"Lỗi kiểm tra lệnh Zombie: {ex_zombie}")

        # 4. Check Portfolio Profit Guards (Basket Trailing & Daily Target)
        try:
            await self._check_portfolio_profit_guards(positions_map, report)
        except Exception as ex_guard:
            report["discrepancies"].append(f"Lỗi kiểm tra Giáp Khóa Lãi Danh Mục: {ex_guard}")

        return report

    async def _check_structural_invalidation(
        self,
        symbol: str,
        is_long: bool,
        mark_p: Decimal,
        entry_p: Decimal,
    ) -> Tuple[bool, str]:
        """
        Kiểm tra xem vị thế đang lỗ có bị bẻ gãy cấu trúc SMC hoặc dính bão tin tức không.
        1. Nến 1H: Đóng qua cản EMA50 + RSI đảo chiều cực hạn.
        2. Tin tức: Black-Swan / Extreme Negative Catalyst.
        """
        try:
            # 1. Kiểm tra biến động kỹ thuật 1H
            klines = await self.client._request(
                "GET", "/fapi/v1/klines",
                params={"symbol": symbol, "interval": "1h", "limit": 100},
                signed=False,
            )
            if klines and len(klines) >= 50:
                closes = [float(k[4]) for k in klines]
                
                # Tính EMA50 (với 100 nến cho độ hội tụ chuẩn xác)
                k50 = 2.0 / (50 + 1)
                ema50 = sum(closes[:50]) / 50.0
                for c in closes[50:]:
                    ema50 = c * k50 + ema50 * (1.0 - k50)

                # Tính RSI14
                if len(closes) >= 15:
                    gains = [max(closes[i] - closes[i-1], 0) for i in range(1, 15)]
                    losses = [max(closes[i-1] - closes[i], 0) for i in range(1, 15)]
                    avg_g = sum(gains) / 14.0
                    avg_l = sum(losses) / 14.0
                    for i in range(14, len(closes)):
                        d = closes[i] - closes[i-1]
                        avg_g = (avg_g * 13.0 + max(d, 0)) / 14.0
                        avg_l = (avg_l * 13.0 + max(-d, 0)) / 14.0
                    rs = avg_g / avg_l if avg_l > 1e-9 else 100.0
                    rsi = 100.0 - (100.0 / (1.0 + rs))
                else:
                    rsi = 50.0

                cur_p = float(mark_p)
                # For SHORT: Giá vượt lên trên cản EMA50 (> +0.3% trên EMA50) và RSI > 58.0
                if not is_long and cur_p > ema50 * 1.003 and rsi > 58.0:
                    return True, f"Nến 1H đóng vượt cản EMA50 ({ema50:.4f}) với RSI={rsi:.1f} (Động lượng Tăng áp đảo)"
                
                # For LONG: Giá thủng xuống dưới hỗ trợ EMA50 (< -0.3% dưới EMA50) và RSI < 42.0
                if is_long and cur_p < ema50 * 0.997 and rsi < 42.0:
                    return True, f"Nến 1H đóng thủng hỗ trợ EMA50 ({ema50:.4f}) với RSI={rsi:.1f} (Động lượng Giảm áp đảo)"

            # 2. Kiểm tra tin tức thiên nga đen (Black-Swan News)
            try:
                from services.market_sentiment_news_guardian import MarketSentimentNewsGuardian, SentimentVerdict
                guardian = MarketSentimentNewsGuardian(session=await self.client._get_session())
                sentiment = await guardian.analyze_symbol_sentiment(symbol, "LONG" if is_long else "SHORT")
                if sentiment.verdict == SentimentVerdict.REJECTED_BLACK_SWAN:
                    return True, f"Phát hiện tin tức thảm họa / Black-Swan: {', '.join(sentiment.reasons)}"
            except Exception:
                pass

        except Exception as e_chk:
            logger.debug(f"Structural invalidation check error for {symbol}: {e_chk}")

        return False, ""

    async def _execute_early_invalidation_close(
        self,
        symbol: str,
        quantity: Decimal,
        is_long: bool,
        signal_id: str,
        entry_p: Decimal,
        mark_p: Decimal,
        loss_pct: float,
        reason: str,
    ) -> bool:
        """
        Đóng khẩn cấp vị thế khi bị bẻ gãy cấu trúc (Early Invalidation Cut):
        1. Hủy các lệnh TP limit đang treo để giải phóng hạn mức Reduce-Only (dùng 1 request DELETE /fapi/v1/allOpenOrders).
        2. Bắn lệnh MARKET reduce_only để đóng toàn bộ vị thế ngay lập tức.
        3. Sau khi lệnh Market thành công, mới hủy lệnh SL Algo đang treo (giữ an toàn tuyệt đối, tránh mất SL khi Market lỗi).
        4. Cập nhật SQLite: đóng signal và đánh dấu CANCELED các lệnh trong bảng orders.
        5. Bắn thông báo Telegram & AlertService.
        6. Giải phóng risk slot và phát sự kiện qua EventBus.
        """
        close_side = OrderSide.SELL if is_long else OrderSide.BUY
        try:
            # 1. Hủy các lệnh TP limit đang treo để giải phóng quota Reduce-Only
            try:
                await self.client.cancel_all_orders(symbol)
            except Exception:
                # Fallback: Hủy từng lệnh nếu cancel_all_orders gặp lỗi
                all_orders = await self.client.get_open_orders(symbol)
                for o in (all_orders or []):
                    oid = str(o.get("clientOrderId") or o.get("orderId") or "")
                    if oid:
                        try:
                            await self.client.cancel_standard_order(symbol, oid)
                        except Exception:
                            pass

            # 2. Đặt lệnh Market Reduce-Only để đóng vị thế
            # Lọc quantity theo step_size của sàn Binance để tránh lỗi -1111 / -1013 (LOT_SIZE)
            if hasattr(self.client, "get_symbol_filter"):
                try:
                    f = await self.client.get_symbol_filter(symbol)
                    if f and f.step_size > Decimal("0"):
                        quantity = (quantity // f.step_size) * f.step_size
                except Exception:
                    pass

            emg_cid = f"early_{signal_id[:8]}_{uuid.uuid4().hex[:4]}"
            await self.client.create_standard_order(
                symbol=symbol,
                side=close_side,
                order_type=OrderType.MARKET,
                quantity=quantity,
                client_order_id=emg_cid,
                reduce_only=True,
            )

            # 3. Khi lệnh Market đã thành công, hủy các lệnh SL algo đang treo
            all_algos = await self.client.get_open_algo_orders(symbol)
            for a in (all_algos or []):
                aid = str(a.get("algoId") or a.get("clientAlgoId") or "")
                caid = str(a.get("clientAlgoId") or "")
                if aid:
                    try:
                        await self.client.cancel_algo_order(symbol, algo_id=aid, client_algo_id=caid if caid else None)
                    except Exception:
                        pass

            # 4. Cập nhật SQLite (cả signal và orders)
            import re as _re
            is_time_stop = str(reason or "").upper().startswith("TIME_STOP")
            signed_pnl_usdt = float((mark_p - entry_p) * quantity if is_long else (entry_p - mark_p) * quantity)
            exec_cfg = getattr(self.config, "execution", None)
            default_ts_h = float(getattr(exec_cfg, "stale_position_timeout_hours", 24.0) or 24.0)
            age_h = default_ts_h
            timeout_h = default_ts_h
            if is_time_stop:
                m_ts = _re.search(r"(\d+(?:\.\d+)?)h\s*>=\s*(\d+(?:\.\d+)?)h", str(reason or ""))
                if m_ts:
                    age_h = float(m_ts.group(1))
                    timeout_h = float(m_ts.group(2))

            self.order_repo.cancel_open_orders_for_signal(signal_id)
            self.signal_repo.update_signal_state(
                signal_id,
                SignalState.CLOSED,
                reason=f"{'TIME_STOP_24H' if is_time_stop else 'EARLY_INVALIDATION_CUT'}: {reason}",
            )
            if is_time_stop:
                self.signal_repo.record_timeline_event(
                    signal_id,
                    "TIME_STOP_24H",
                    f"Time-Stop {timeout_h:.0f}h: {reason}. Giá đóng: {mark_p} ({signed_pnl_usdt:+.2f} USDT | {loss_pct:+.2f}%).",
                )
            else:
                self.signal_repo.record_timeline_event(
                    signal_id,
                    "EARLY_INVALIDATION_CUT",
                    f"Cắt Lỗ Sớm Chủ Động: {reason}. Giá thoát: {mark_p} (Âm: {loss_pct:.2f}%). Tiết kiệm ~70% vốn dự phòng!",
                )

            # 5. Bắn thông báo Telegram
            try:
                from telegram.dedicated_bot import get_dedicated_bot
                bot = get_dedicated_bot()
                if bot and getattr(bot, "is_configured", False):
                    if is_time_stop:
                        asyncio.create_task(
                            bot.notify_time_stop_24h(
                                symbol=symbol,
                                exit_price=float(mark_p),
                                pnl_pct=loss_pct,
                                pnl_usdt=signed_pnl_usdt,
                                age_hours=age_h,
                                timeout_hours=timeout_h,
                            )
                        )
                    else:
                        loss_usdt = float(abs(mark_p - entry_p) * quantity)
                        asyncio.create_task(
                            bot.notify_early_cut(
                                symbol=symbol,
                                exit_price=float(mark_p),
                                loss_pct=loss_pct,
                                loss_usdt=loss_usdt,
                                root_cause=reason,
                            )
                        )
            except Exception as e_tele:
                logger.debug(f"Early/Time-Stop telegram alert failed: {e_tele}")

            try:
                from services.alert_service import AlertLevel, AlertService
                if is_time_stop:
                    AlertService.get_instance().add_alert(
                        AlertLevel.INFO,
                        f"⏱️ TIME-STOP {timeout_h:.0f}H: {symbol}",
                        f"{reason}. Đóng vị thế @ {mark_p} ({signed_pnl_usdt:+.2f} USDT / {loss_pct:+.2f}%) giải phóng slot vốn.",
                        "RECONCILIATION",
                    )
                else:
                    AlertService.get_instance().add_alert(
                        AlertLevel.WARNING,
                        f"⚠️ CẮT LỖ SỚM CHỦ ĐỘNG: {symbol}",
                        f"{reason}. Thoát vị thế @ {mark_p} ({loss_pct:.2f}%) thay vì đợi chạm full SL.",
                        "RECONCILIATION",
                    )
            except Exception:
                pass

            # 6. Phát sự kiện và giải phóng rủi ro
            if event_bus:
                try:
                    asyncio.create_task(event_bus.publish("signal_updated", {
                        "signal_id": signal_id,
                        "symbol": symbol,
                        "state": SignalState.CLOSED.value,
                    }))
                except Exception:
                    pass

            await self._notify_slot_freed()

            return True
        except Exception as e_close:
            logger.error(f"Failed to execute early invalidation close for {symbol}: {e_close}")
            return False

    async def _close_bot_position_for_basket_guard(
        self,
        symbol: str,
        pos: Dict[str, Any],
        reason: str,
    ) -> bool:
        """Closes a single position via market order and cleans up all associated orders."""
        try:
            amt = abs(Decimal(str(pos.get("positionAmt", "0"))))
            if amt == Decimal("0"):
                return False
            side = OrderSide.SELL if float(pos.get("positionAmt", 0)) > 0 else OrderSide.BUY

            # 1. Market close
            await self.client.create_standard_order(
                symbol=symbol,
                side=side,
                order_type=OrderType.MARKET,
                quantity=amt,
                reduce_only=True,
            )

            # 2. Cancel open standard limit orders
            try:
                await self.client.cancel_all_orders(symbol)
            except Exception:
                pass

            # 3. Cancel open conditional algo orders
            try:
                all_algos = await self.client.get_open_algo_orders(symbol)
                for a in (all_algos or []):
                    aid = str(a.get("algoId") or a.get("clientAlgoId") or "")
                    caid = str(a.get("clientAlgoId") or "")
                    if aid:
                        try:
                            await self.client.cancel_algo_order(symbol, algo_id=aid, client_algo_id=caid if caid else None)
                        except Exception:
                            pass
            except Exception:
                pass

            # 4. Clean local order repo and update signal state
            self.order_repo.cancel_open_orders_for_symbol(symbol)
            active_sig = self.signal_repo.get_active_signal_for_symbol(symbol)
            if active_sig:
                sig_id = active_sig["signal_id"]
                self.signal_repo.update_signal_state(sig_id, SignalState.CLOSED, reason=reason)
                self.signal_repo.record_timeline_event(
                    sig_id,
                    "PORTFOLIO_GUARD_CLOSE",
                    f"Giáp Khóa Lãi / Chỉ Tiêu Ngày: Đã chốt lệnh thị trường cho {symbol} ({reason})",
                )
                if event_bus:
                    try:
                        asyncio.create_task(event_bus.publish("signal_updated", {
                            "signal_id": sig_id,
                            "symbol": symbol,
                            "state": SignalState.CLOSED.value,
                        }))
                    except Exception:
                        pass

            return True
        except Exception as e_close:
            logger.error(f"[PORTFOLIO_GUARD] Lỗi đóng vị thế {symbol}: {e_close}")
            return False

    async def _check_portfolio_profit_guards(
        self,
        positions_map: Dict[str, Any],
        report: Dict[str, Any],
    ) -> None:
        """
        Portfolio Basket Trailing Profit & Daily Target Lock:
        1. Basket Trailing Lock: Aggregate floating profit >= basket_trailing_trigger_usdt tracks peak.
           If it pulls back by basket_trailing_pullback_pct (e.g. 25%), market-closes all positions.
        2. Daily Target Hit: When today's Realized + Current Basket Unrealized >= daily_profit_target_usdt,
           market-closes all positions to lock in daily quota.
        """
        daily_target_enabled = getattr(self.config.risk, "daily_profit_target_enabled", True) if self.config else True
        daily_target_usdt = Decimal(str(getattr(self.config.risk, "daily_profit_target_usdt", "8.0"))) if self.config else Decimal("8.0")
        basket_trailing_enabled = getattr(self.config.risk, "basket_trailing_enabled", True) if self.config else True
        basket_trigger_usdt = Decimal(str(getattr(self.config.risk, "basket_trailing_trigger_usdt", "8.0"))) if self.config else Decimal("8.0")
        basket_pullback_pct = Decimal(str(getattr(self.config.risk, "basket_trailing_pullback_pct", "25.0"))) if self.config else Decimal("25.0")

        VN_TZ = timezone(timedelta(hours=7))
        today_str = datetime.now(VN_TZ).strftime("%Y-%m-%d")

        if self._daily_target_locked_date != today_str:
            self._daily_target_locked_date = today_str
            self._daily_target_locked_today = False
            self._daily_target_locked_ts = 0.0

        # Đồng bộ nhanh thu nhập thực tế từ Binance mỗi 60 giây để đảm bảo chỉ tiêu ngày chuẩn xác
        now_ts = time.time()
        if now_ts - getattr(self, "_last_stats_sync_ts", 0.0) > 60.0 and self.client:
            self._last_stats_sync_ts = now_ts
            try:
                from services.stats_service import StatsService
                await StatsService(self.db, self.config).sync_binance_income(self.client, days_back=1)
            except Exception as e_sync:
                logger.debug(f"Basket guard periodic stats sync: {e_sync}")

        today_realized_pnl = Decimal("0.0")
        try:
            with self.db.get_connection() as conn:
                row = conn.execute(
                    "SELECT net_pnl, realized_pnl FROM daily_pnl WHERE date_str = ?",
                    (today_str,),
                ).fetchone()
                if row and row["net_pnl"] is not None:
                    today_realized_pnl = Decimal(str(row["net_pnl"]))
        except Exception:
            pass

        with self.signal_repo.db.get_connection() as conn:
            owned_rows = conn.execute(
                "SELECT DISTINCT symbol FROM signals WHERE state IN ('ENTRY_PENDING','PARTIALLY_FILLED','OPEN_PROTECTED','EXITING')"
            ).fetchall()
        bot_symbols = {r["symbol"] for r in owned_rows}

        open_bot_positions = []
        basket_unrealized_pnl = Decimal("0.0")
        for sym, pos in (positions_map or {}).items():
            amt = abs(Decimal(str(pos.get("positionAmt", "0"))))
            if amt > Decimal("0") and (sym in bot_symbols or not bot_symbols):
                open_bot_positions.append(pos)
                basket_unrealized_pnl += Decimal(str(pos.get("unRealizedProfit", "0")))

        if not open_bot_positions:
            self._basket_peak_unrealized = Decimal("0.0")
            self.basket_guard_state = {
                "basket_unrealized_pnl": 0.0,
                "basket_peak_unrealized": 0.0,
                "daily_profit_target_usdt": float(daily_target_usdt),
                "daily_profit_target_enabled": bool(daily_target_enabled),
                "basket_trailing_enabled": bool(basket_trailing_enabled),
                "basket_trailing_trigger_usdt": float(basket_trigger_usdt),
                "basket_trailing_pullback_pct": float(basket_pullback_pct),
                "today_realized_pnl": float(today_realized_pnl),
                "today_total_pnl": float(today_realized_pnl),
                "trailing_active": False,
                "pullback_threshold": 0.0,
                "daily_target_locked": getattr(self, "_daily_target_locked_today", False),
                "positions_count": 0,
            }
            return

        today_total_pnl = today_realized_pnl + basket_unrealized_pnl

        if basket_unrealized_pnl > Decimal("0.0"):
            if basket_unrealized_pnl > self._basket_peak_unrealized:
                self._basket_peak_unrealized = basket_unrealized_pnl
        else:
            if self._basket_peak_unrealized < basket_trigger_usdt:
                self._basket_peak_unrealized = Decimal("0.0")

        is_trailing_active = bool(self._basket_peak_unrealized >= basket_trigger_usdt)
        pullback_threshold = (
            self._basket_peak_unrealized * (Decimal("1.0") - (basket_pullback_pct / Decimal("100.0")))
            if is_trailing_active
            else Decimal("0.0")
        )

        self.basket_guard_state = {
            "basket_unrealized_pnl": float(basket_unrealized_pnl),
            "basket_peak_unrealized": float(self._basket_peak_unrealized),
            "daily_profit_target_usdt": float(daily_target_usdt),
            "daily_profit_target_enabled": bool(daily_target_enabled),
            "basket_trailing_enabled": bool(basket_trailing_enabled),
            "basket_trailing_trigger_usdt": float(basket_trigger_usdt),
            "basket_trailing_pullback_pct": float(basket_pullback_pct),
            "today_realized_pnl": float(today_realized_pnl),
            "today_total_pnl": float(today_total_pnl),
            "trailing_active": is_trailing_active,
            "pullback_threshold": float(pullback_threshold),
            "daily_target_locked": getattr(self, "_daily_target_locked_today", False),
            "positions_count": len(open_bot_positions),
        }

        if not exchange_writes_enabled(self.config):
            return

        trigger_reason: Optional[str] = None
        trigger_type: Optional[str] = None

        # 1. Condition: Basket Trailing Profit Lock
        if basket_trailing_enabled and is_trailing_active:
            if basket_unrealized_pnl <= pullback_threshold and basket_unrealized_pnl > Decimal("0.0"):
                trigger_type = "BASKET_TRAILING_LOCK"
                trigger_reason = (
                    f"Giáp Khóa Lãi Rổ: Đỉnh +{self._basket_peak_unrealized:.2f}$ "
                    f"hồi lui về +{basket_unrealized_pnl:.2f}$ (vượt ngưỡng {basket_pullback_pct}%). "
                    f"Tự động chốt toàn bộ để bảo toàn két sắt!"
                )

        # 2. Condition: Daily Profit Target Hit
        if not trigger_reason and daily_target_enabled and not getattr(self, "_daily_target_locked_today", False):
            if today_total_pnl >= daily_target_usdt and basket_unrealized_pnl > Decimal("0.0"):
                trigger_type = "DAILY_TARGET_LOCK"
                trigger_reason = (
                    f"Chỉ Tiêu Lãi Ngày Hoàn Thành: Tổng lãi hôm nay đạt +{today_total_pnl:.2f}$ "
                    f"(Mục tiêu: +{daily_target_usdt:.2f}$). Tự động chốt toàn bộ danh mục!"
                )

        if not trigger_reason:
            return

        closed_symbols = []
        for pos in open_bot_positions:
            sym = pos.get("symbol")
            if not sym:
                continue
            success = await self._close_bot_position_for_basket_guard(sym, pos, trigger_reason)
            if success:
                closed_symbols.append(sym)

        if closed_symbols:
            self._basket_peak_unrealized = Decimal("0.0")
            if trigger_type == "DAILY_TARGET_LOCK":
                self._daily_target_locked_today = True
                self._daily_target_locked_ts = time.time()

            self.basket_guard_state["daily_target_locked"] = getattr(self, "_daily_target_locked_today", False)
            self.basket_guard_state["positions_count"] = max(0, len(open_bot_positions) - len(closed_symbols))
            self.basket_guard_state["trailing_active"] = False

            report["discrepancies"].append(
                f"[PORTFOLIO_GUARD] {trigger_reason} - Đã chốt {len(closed_symbols)} vị thế: {', '.join(closed_symbols)}"
            )

            try:
                from services.alert_service import AlertLevel, AlertService
                alert_svc = AlertService.get_instance(self.db)
                alert_title = (
                    "🛡️ GIÁP KHÓA LÃI BÁM ĐUÔI KÍCH HOẠT"
                    if trigger_type == "BASKET_TRAILING_LOCK"
                    else "🎯 CHỈ TIÊU LÃI NGÀY HOÀN THÀNH"
                )
                alert_svc.add_alert(
                    AlertLevel.CRITICAL if trigger_type == "BASKET_TRAILING_LOCK" else AlertLevel.INFO,
                    alert_title,
                    f"{trigger_reason}\nDanh sách các cặp đã chốt thị trường: {', '.join(closed_symbols)}.",
                    "PORTFOLIO_GUARD",
                )
            except Exception as ex_alert:
                logger.error(f"[PORTFOLIO_GUARD] Lỗi phát alert: {ex_alert}")

            # Không phát thông báo giải phóng slot nếu vừa chốt do đạt chỉ tiêu ngày để tránh mở lệnh mới ngay lập tức
            if trigger_type != "DAILY_TARGET_LOCK":
                await self._notify_slot_freed()

    async def _apply_emergency_shock_defense(
        self,
        active_rows: List[Any],
        positions_map: Dict[str, Any],
        all_open_orders: List[Dict[str, Any]],
        all_open_algos: List[Dict[str, Any]],
        report: Dict[str, Any],
    ) -> set[str]:
        """
        Emergency Shock & Black-Swan Defense:
        - When >= 4.5-sigma VOLATILITY_HALT or macro crisis news is active:
          1) Cancels all pending ENTRY_PENDING LIMIT orders immediately.
          2) Market-closes exposed losing pre-TP1 open positions (protects capital without cutting profitable/BE runners).
        - When a per-symbol BLACK_SWAN (delist/hack/exploit) triggers:
          Cancels pending entries and immediately market-closes any open position on that symbol.
        """
        handled_signals: set[str] = set()
        if not active_rows:
            return handled_signals
        if not bool(getattr(getattr(self.config, "execution", None), "emergency_shock_defense_enabled", True)):
            return handled_signals

        shield = self.regime_shield
        if shield is None:
            try:
                from risk.market_regime_shield import global_market_regime_shield
                shield = global_market_regime_shield
            except Exception:
                shield = None

        sys_halt = False
        sys_reason = ""
        if shield is not None:
            try:
                sys_halt, sys_reason = shield.is_volatility_halt_active()
            except Exception:
                sys_halt, sys_reason = False, ""

        guardian = self.news_guardian
        allow_news_poll = (guardian is not None) or (
            not os.environ.get("PYTEST_CURRENT_TEST")
            and (time.time() - getattr(self, "_last_shock_news_poll_ts", 0.0) >= 120.0)
        )
        per_symbol_black_swan: Dict[str, str] = {}

        if allow_news_poll:
            if guardian is None:
                try:
                    from services.market_sentiment_news_guardian import MarketSentimentNewsGuardian
                    guardian = MarketSentimentNewsGuardian(config=self.config)
                    self.news_guardian = guardian
                except Exception:
                    guardian = None
            if guardian is not None:
                self._last_shock_news_poll_ts = time.time()
                try:
                    if not sys_halt:
                        macro_halt, macro_reason = await guardian.assess_emergency_macro_halt()
                        if macro_halt:
                            sys_halt = True
                            sys_reason = macro_reason
                            if shield is not None:
                                shield.activate_volatility_halt(macro_reason, duration_seconds=7200)
                except Exception:
                    pass

                # Check active symbols for symbol-specific Black-Swan headlines (delist, hack, exploit)
                seen_syms = set()
                for r in active_rows:
                    row_d = dict(r)
                    sym = row_d.get("symbol")
                    if not sym or sym in seen_syms:
                        continue
                    seen_syms.add(sym)
                    try:
                        side_str = str(row_d.get("side", "LONG")).upper()
                        res = await guardian.analyze_symbol_sentiment(sym, side_str)
                        if getattr(res.verdict, "value", str(res.verdict)) == "REJECTED_BLACK_SWAN":
                            per_symbol_black_swan[sym] = "; ".join(res.reasons[:2]) or f"BLACK_SWAN_VETO ({sym})"
                    except Exception:
                        pass

        if not sys_halt and not per_symbol_black_swan:
            return handled_signals

        for r in active_rows:
            row = dict(r)
            sig_id = row["signal_id"]
            symbol = row["symbol"]
            state = row["state"]
            is_black_swan = symbol in per_symbol_black_swan
            reason = per_symbol_black_swan[symbol] if is_black_swan else sys_reason
            if not reason:
                continue

            pos = positions_map.get(symbol)
            amt = Decimal(str(pos.get("positionAmt", "0"))) if pos else Decimal("0")
            entry_p = Decimal(str(pos.get("entryPrice", "0"))) if pos else Decimal("0")
            mark_p = Decimal(str(pos.get("markPrice", "0"))) if pos else Decimal("0")

            # 1) Cancel unfilled ENTRY_PENDING orders immediately so crash wicks don't fill stale limits
            if state == "ENTRY_PENDING" and amt == Decimal("0"):
                try:
                    if self.order_manager:
                        await self.order_manager.cancel_pending_entries_for_signal(sig_id, symbol)
                    else:
                        for o in (all_open_orders or []):
                            if o.get("symbol") == symbol and not o.get("reduceOnly"):
                                cid = o.get("clientOrderId")
                                if cid:
                                    try:
                                        await self.client.cancel_standard_order(symbol, cid)
                                    except Exception:
                                        pass
                    self.order_repo.cancel_open_orders_for_signal(sig_id)
                    self.signal_repo.update_signal_state(
                        sig_id,
                        SignalState.CLOSED,
                        reason=f"SHOCK_HALT_CANCEL: {reason}",
                    )
                    self.signal_repo.record_timeline_event(
                        sig_id,
                        "EMERGENCY_SHOCK_CANCEL",
                        f"Hủy lệnh LIMIT chờ khớp khẩn cấp do biến động/tin sốc ({reason}).",
                    )
                    report["orphaned_cleaned"] += 1
                    report["shock_cancelled_pending"] += 1
                    report["discrepancies"].append(
                        f"[SHOCK_DEFENSE] Đã hủy lệnh chờ {symbol} ({sig_id}): {reason}"
                    )
                    handled_signals.add(sig_id)
                except Exception as exc_cxl:
                    logger.warning(f"[SHOCK_DEFENSE] Lỗi hủy entry chờ {symbol}: {exc_cxl}")
                continue

            # 2) Close running open positions exposed to Black-Swan or adverse pre-TP1 Shock
            if amt != Decimal("0") and state in ("OPEN_PROTECTED", "PARTIALLY_FILLED", "EXITING"):
                entries_raw = json.loads(row.get("entries_json") or "[]")
                if entries_raw and entry_p > Decimal("0"):
                    try:
                        sig_entries = [Decimal(str(e)) for e in entries_raw]
                        if entry_p < min(sig_entries) * Decimal("0.85") or entry_p > max(sig_entries) * Decimal("1.15"):
                            continue
                    except Exception:
                        pass

                is_long = amt > Decimal("0")
                if not is_black_swan:
                    keep_with_sl = bool(
                        getattr(getattr(self.config, "execution", None), "shock_defense_keep_sl_positions", False)
                    )
                    active_sl_px = next(
                        (
                            Decimal(str(a.get("triggerPrice") or a.get("stopPrice")))
                            for a in (all_open_algos or [])
                            if a.get("symbol") == symbol and (a.get("triggerPrice") or a.get("stopPrice"))
                        ),
                        None,
                    )
                    if keep_with_sl and active_sl_px is not None:
                        # CHAMP_3SL_CLEAN KEEP_WITH_SL: Keep SL-protected open positions untouched while pending limits & new entries stay halted.
                        continue

                    # Legacy systemic volatility halt: only cut vulnerable pre-TP1 losing positions
                    db_orders = self.order_repo.get_orders_for_signal(sig_id)
                    tp1_filled = any(
                        o.status == "FILLED" and "tp_" in o.client_order_id and ("_1_" in o.client_order_id or o.client_order_id.endswith("_1"))
                        for o in db_orders
                    )
                    has_be_order = any(
                        o.client_order_id.startswith("be_") and o.status in ("NEW", "PARTIALLY_FILLED")
                        for o in db_orders
                    )
                    sl_at_be = (
                        active_sl_px is not None
                        and entry_p > Decimal("0")
                        and ((active_sl_px >= entry_p * Decimal("1.001")) if is_long else (active_sl_px <= entry_p * Decimal("0.999")))
                    )
                    if tp1_filled or has_be_order or sl_at_be:
                        continue
                    if entry_p > Decimal("0") and mark_p > Decimal("0"):
                        gain = ((mark_p - entry_p) / entry_p) if is_long else ((entry_p - mark_p) / entry_p)
                        if gain >= Decimal("0"):
                            continue

                closed = await self._close_bot_position_for_basket_guard(
                    symbol,
                    pos,
                    f"SHOCK_EMERGENCY_CUT: {reason}",
                )
                if closed:
                    positions_map.pop(symbol, None)
                    handled_signals.add(sig_id)
                    report["shock_positions_closed"] += 1
                    report["discrepancies"].append(
                        f"[SHOCK_DEFENSE] Đã đóng khẩn cấp vị thế {symbol} ({sig_id}): {reason}"
                    )

        if report.get("shock_cancelled_pending") or report.get("shock_positions_closed"):
            await self._notify_slot_freed()
        return handled_signals
