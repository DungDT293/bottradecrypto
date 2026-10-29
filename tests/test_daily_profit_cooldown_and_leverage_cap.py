import pytest
import time
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock
from config.config import AppConfig
from core.enums import ExecutionMode
from services.gemini_autonomous_trader import GeminiAutonomousTrader

@pytest.mark.asyncio
async def test_leverage_capped_strictly_at_25x():
    config = AppConfig()
    config.mode = ExecutionMode.LIVE
    config.live_trading_enabled = True
    config.ferrari_mode_enabled = True
    config.risk.max_leverage = 50  # User might configure high leverage
    
    mock_binance = AsyncMock()
    mock_binance.get_open_positions.return_value = []
    mock_binance.get_position.return_value = {"positionAmt": "0.001"}
    mock_filter = MagicMock()
    mock_filter.tick_size = Decimal("0.0001")
    mock_filter.step_size = Decimal("1")
    mock_filter.min_qty = Decimal("1")
    mock_filter.min_notional = Decimal("5")
    mock_binance.get_symbol_filter.return_value = mock_filter
    mock_binance.get_account_equity.return_value = Decimal("100.0")
    mock_binance.set_leverage.return_value = 25
    mock_binance.set_margin_mode.return_value = "CROSSED"
    mock_binance.create_standard_order.return_value = {"orderId": "123", "status": "FILLED", "avgPrice": "80000"}
    mock_binance.create_algo_order.return_value = {"algoId": "456"}
    
    mock_repo = MagicMock()
    mock_repo.create_signal.return_value = "sig_123"
    mock_om = MagicMock()
    mock_om.record_order.return_value = None
    
    trader = GeminiAutonomousTrader(
        config=config,
        binance_client=mock_binance,
        signal_repo=mock_repo,
        order_manager=mock_om,
        entry_enabled_provider=lambda: True,
        engine_status_provider=lambda: "RUNNING_LISTEN",
    )
    
    setup = {
        "symbol": "BTCUSDT",
        "direction": "LONG",
        "entry_price": 80000.0,
        "stop_loss": 79500.0, # 0.625% distance -> 0.75 / 0.00625 = 120x theoretical
        "take_profit_1": 81000.0,
        "take_profit_2": 82000.0,
        "take_profit_3": 83000.0,
        "has_setup": True,
        "confidence": 90,
        "risk_verdict": "APPROVED",
        "source": "Quantum AI",
    }
    
    trader.last_scan_time = "2026-10-29T00:00:00+00:00"
    trader.last_scan_results = [setup]
    
    res = await trader.execute_setup(setup, bypass_cooldown=True)
    assert res is not None
    assert res.get("status") == "SUCCESS"
    
    mock_binance.set_leverage.assert_called_once()
    lev_arg = mock_binance.set_leverage.call_args[0][1]
    assert lev_arg <= 25, f"Leverage {lev_arg} exceeded maximum allowed ceiling of 25x"
    assert lev_arg == 25 or lev_arg == 20

@pytest.mark.asyncio
async def test_daily_profit_target_cooldown_blocks_execution():
    config = AppConfig()
    config.mode = ExecutionMode.LIVE
    config.live_trading_enabled = True
    config.ferrari_mode_enabled = True
    config.risk.daily_profit_cooldown_hours = 4.0
    
    mock_reconciler = MagicMock()
    mock_reconciler.is_daily_profit_target_cooldown_active.return_value = (
        True,
        7200.0,
        "Chỉ tiêu lãi ngày đã hoàn thành (+3.60$). Hệ thống đang nghỉ ngơi 4.0h để bảo vệ két sắt (còn lại 2.0h)."
    )
    
    trader = GeminiAutonomousTrader(
        config=config,
        binance_client=AsyncMock(),
        entry_enabled_provider=lambda: True,
        engine_status_provider=lambda: "RUNNING_LISTEN",
        reconciler_provider=lambda: mock_reconciler,
    )
    
    setup = {
        "symbol": "ETHUSDT",
        "direction": "LONG",
        "entry_price": 2400.0,
        "stop_loss": 2350.0,
        "take_profit_1": 2450.0,
        "take_profit_2": 2500.0,
        "take_profit_3": 2550.0,
        "has_setup": True,
        "confidence": 88,
        "risk_verdict": "APPROVED",
        "source": "Quantum AI",
    }
    
    trader.last_scan_time = "2026-10-29T00:00:00+00:00"
    trader.last_scan_results = [setup]
    
    res = await trader.execute_setup(setup)
    assert res is not None
    assert res.get("status") == "SKIPPED"
    assert "DAILY_PROFIT_TARGET_COOLDOWN" in res.get("reason", "")
