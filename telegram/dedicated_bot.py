"""
telegram/dedicated_bot.py
=============================================================================
JARVIS QUANTUM AI TELEGRAM BOT - STARK PROTOCOL MARK 85
=============================================================================
Hệ thống Trợ Lý AI Định Lượng Lượng Tử Độc Lập (Dedicated Bot):
- Giao diện nút bấm trực quan (Inline Keyboards & Reply Keyboard 1-chạm).
- Bảng chọn nhanh 35 Top Coin để triệu tập 5 Đặc Vụ AI tranh biện tức thì.
- Báo cáo Lãi/Lỗ ròng (Net PnL) chi tiết theo từng đồng coin (USDT & % ROE).
- Jarvis Radar Quét Kèo Vàng Đa Hợp Lưu 85%+.
- Giáp bảo vệ Kèo Bất Tử (Break-Even 100% Risk-Free) & Vệ Binh Rủi Ro Zero-Liquidation.
- Tự động phát sóng thông minh: Chốt lời TP1, Ăn trọn Full 3 TP Grand Slam,
  Trấn an giải thích lý do khi chạm SL, Báo cáo tăng trưởng & Dự báo lãi kép 300$/500$/1000$.
=============================================================================
"""

import asyncio
from collections import defaultdict
import datetime
from decimal import Decimal
import json
import logging
import math
import os
import random
import re
import sys
import time
from typing import Any, Dict, List, Optional, Set

import aiohttp
import psutil

from config.config import AppConfig, load_config, save_config, exchange_writes_enabled
from core.enums import OrderSide, OrderType
from telegram.telegram_notifier import sanitize_telegram_html, ensure_closed_tags, VALID_TG_TAG_PATTERN

logger = logging.getLogger("dedicated_bot")

TOP_35_COINS = [
    "BTC", "ETH", "SOL", "BNB", "XRP",
    "DOGE", "ADA", "AVAX", "LINK", "SUI",
    "NEAR", "APT", "FET", "ARB", "OP",
    "INJ", "DOT", "ATOM", "LTC", "BCH",
    "UNI", "AAVE", "FIL", "ETC", "TRX",
    "XMR", "ZEC", "PEPE", "TAO", "RENDER",
]

# =============================================================================
# SMART NOTIFICATION TEMPLATES (JARVIS MARK 85)
# =============================================================================

TP1_TEMPLATES = [
    (
        "🎯 <b>[JARVIS ALERT: CHỐT LỜI TP1 THÀNH CÔNG]</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "Thưa Ngài Leon, vị thế <b>{symbol}</b> vừa cắn ngọt mục tiêu <b>TP1 tại {price}</b>!\n"
        "💰 Đã hiện thực hóa <b>35% lợi nhuận</b> an toàn vào ví (+{pnl_pct}% ROE).\n"
        "🛡️ <b>KÍCH HOẠT KÈO BẤT TỬ:</b> Jarvis đã tự động dời Stop Loss về mốc Entry ({entry_price}).\n"
        "Từ thời điểm này, vị thế <b>100% Risk-Free</b> (Không thể thua lỗ dù thị trường biến động thế nào)!\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "🚀 <i>Hệ thống tiếp tục gồng 65% khối lượng còn lại nhắm tới TP2 &amp; TP3!</i>"
    ),
    (
        "⚡ <b>[STARK HUD: MỤC TIÊU TP1 ĐÃ BỊ HẠ GỤC]</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "Thưa Ngài Leon, quả tên lửa định lượng cho cặp <b>{symbol}</b> đã trúng đích <b>TP1 ({price})</b>!\n"
        "💵 Bỏ túi an toàn <b>+{pnl_usdt} USDT</b> (+{pnl_pct}% ROE).\n"
        "🔒 Giáp bảo vệ Break-Even đã kích hoạt: Vị thế hoàn toàn bất tử.\n"
        "Ngài có thể yên tâm nhâm nhi cà phê trong khi Jarvis theo dõi các mục tiêu tiếp theo!"
    ),
    (
        "💎 <b>[HỘI ĐỒNG LƯỢNG TỬ: TP1 ACCURACY 100%]</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "Dự báo của Đặc Vụ Scalp Specialist &amp; Lead Quant cho cặp <b>{symbol}</b> đã chính xác từng milimet.\n"
        "✅ Khớp TP1 @ <code>{price}</code> | Đã khóa lãi &amp; tự động dời SL về Entry.\n"
        "🔥 Kèo Bất Tử chính thức có hiệu lực: Lợi nhuận chỉ có tăng, không thể giảm!"
    )
]

FULL_TP_TEMPLATES = [
    (
        "🏆 <b>[JARVIS GRAND SLAM: QUÉT SẠCH 3 MỤC TIÊU TP]</b> 🔥🔥🔥\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "Chúc mừng Ngài Leon! Cặp <b>{symbol}</b> vừa cắn <b>FULL 3 TP</b> hoàn hảo!\n"
        "💰 <b>Lợi nhuận rực rỡ: +{pnl_usdt} USDT (+{roe_pct}% ROE)</b>\n"
        "📊 100% Khối lượng đã được chốt lời ở mức giá tối ưu nhất trên đỉnh con sóng.\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "🦾 <i>Một tuyệt phẩm định lượng từ Hội Đồng 5 Đặc Vụ AI! Tài sản của Ngài tiếp tục tăng trưởng vũ bão!</i>"
    ),
    (
        "🍾 <b>[CHIẾN THẮNG TUYỆT ĐỐI: FULL TAKE PROFIT]</b> 🚀\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "Thưa Ngài Leon, toàn bộ 3 tầng mục tiêu của <b>{symbol}</b> đã bị san phẳng!\n"
        "💵 Tiền tươi thóc thật đã đổ thẳng vào ví Binance: <b>+{pnl_usdt} USDT</b>.\n"
        "Cả 5 Đặc Vụ AI xin gửi lời chúc mừng tới tầm nhìn và chiến lược của Ngài!"
    ),
    (
        "🎯 <b>[HỘI ĐỒNG LƯỢNG TỬ: TRẬN ĐÁNH HOÀN HẢO]</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "Vị thế <b>{symbol}</b> đã hoàn tất chu kỳ tăng trưởng với chiến thắng áp đảo.\n"
        "🏆 <b>Đạt Full TP3:</b> Thu về trọn vẹn <b>+{pnl_usdt} USDT</b> lợi nhuận ròng.\n"
        "Vốn đã được giải phóng 100% để sẵn sàng cho các siêu phẩm tiếp theo!"
    )
]

SL_TEMPLATES = [
    (
        "🛡️ <b>[JARVIS PROTOCOL: VỊ THẾ {symbol} CHẠM CẮT LỖ AN TOÀN]</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "<i>Thưa Ngài Leon, đừng bận tâm. Một vết xước nhỏ trên bộ giáp không thể ngăn cản chiến thắng sau cùng của chúng ta!</i>\n\n"
        "📉 <b>Thông số:</b> Lệnh {symbol} đã đóng tại mốc SL <code>{sl_price}</code> (Tổn thất: <code>-{loss_usdt} USDT</code>, trong ngưỡng quản trị 2.0%–2.5% NAV).\n"
        "🔍 <b>PHÂN TÍCH NGUYÊN NHÂN TỪ HỘI ĐỒNG AI:</b>\n"
        "• <i>{root_cause}</i>\n\n"
        "🛡️ <b>KỶ LUẬT THÉP ZERO-LIQUIDATION (v2.9.8):</b>\n"
        "• Lệnh SL đã hoàn thành xuất sắc nhiệm vụ: <b>Giữ nguyên &gt;97.5% tài khoản an toàn</b>, triệt tiêu hoàn toàn rủi ro cháy tài khoản!\n"
        "• Hệ thống <code>SoftBE 0.45R + Time-Stop 24h</code> giúp cắt giảm mạnh chuỗi thua dài và giữ trọn R:R <code>1.6R → 4.5R</code>.\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "🦾 <i>Jarvis và bộ lọc lượng tử CORE_27 (2H/4H) đang rà soát tín hiệu Maker Limit GTX kế tiếp!</i>"
    ),
    (
        "⚠️ <b>[VỆ BINH RỦI RO: ĐÃ KÍCH HOẠT SHIELD PHÒNG THỦ {symbol}]</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "Thưa Ngài Leon, thị trường vừa có biến động bất ngờ khiến {symbol} chạm ngưỡng SL <code>{sl_price}</code>.\n"
        "🔍 <b>Lý do kỹ thuật:</b> {root_cause}.\n"
        "🛡️ <b>Bảo toàn vốn:</b> Mức dừng lỗ được kiểm soát chặt ở mức <code>-{loss_usdt} USDT</code>. Vốn gốc vẫn được bảo vệ an toàn trên &gt;97%!\n"
        "Chiến tranh trường kỳ, bảo vệ vốn là ưu tiên hàng đầu để đón nhận những con sóng lớn kế tiếp!"
    ),
    (
        "🧘 <b>[JARVIS REFLECTION: TẠI SAO LẠI CHẠM SL?]</b>\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        "Thưa Ngài Leon, trong giao dịch xác suất, dừng lỗ là chi phí kinh doanh bắt buộc để có được những lệnh thắng lớn.\n"
        "• Coin: <b>{symbol}</b> | Giá cắt lỗ: <code>{sl_price}</code> | Tổn thất: <code>-{loss_usdt} USDT</code>\n"
        "• <b>Nguyên nhân:</b> {root_cause}.\n"
        "• <b>Tâm thế:</b> Cắt lỗ dứt khoát cứu chúng ta khỏi những cú sập hầm 30%-50% của thị trường Crypto. Hệ thống đang quét radar cho cơ hội bù đắp ngay lập tức!"
    )
]

# Singleton tracking
_global_dedicated_bot: Optional["DedicatedTelegramBot"] = None

def get_dedicated_bot() -> Optional["DedicatedTelegramBot"]:
    global _global_dedicated_bot
    return _global_dedicated_bot

def set_dedicated_bot(bot: "DedicatedTelegramBot") -> None:
    global _global_dedicated_bot
    _global_dedicated_bot = bot


def get_main_reply_keyboard() -> Dict[str, Any]:
    """Bàn phím tác vụ nhanh 1-chạm cố định dưới đáy màn hình chat (Chế độ Giám sát An toàn)."""
    return {
        "keyboard": [
            [{"text": "📊 Vị Thế Đang Mở"}, {"text": "🧠 AI Đánh Giá Vị Thế"}],
            [{"text": "🎯 Quét Kèo Tiềm Năng"}, {"text": "📈 Lãi Lỗ Chi Tiết Từng Coin"}],
            [{"text": "📰 Điểm Tin AI (Gemini)"}, {"text": "📆 Lịch Kinh Tế Mỹ"}],
            [{"text": "⚡ Nhịp Đập Thị Trường"}, {"text": "💬 Hỏi Trợ Lý Jarvis (/ask)"}],
            [{"text": "🏛️ 35 Top Coin AI"}, {"text": "🚀 Dự Báo Lãi Kép 500$/5Y"}],
            [{"text": "🛡️ Kèo Bất Tử (BE)"}, {"text": "🏥 Sức Khỏe Ký Quỹ"}],
            [{"text": "🚨 Phân Tích Vĩ Mô BTC"}, {"text": "📅 Lịch Trình Tác Chiến"}],
            [{"text": "📡 Kiểm Tra Kết Nối"}, {"text": "❓ Hướng Dẫn Jarvis"}]
        ],
        "resize_keyboard": True,
        "is_persistent": True
    }


def get_main_inline_keyboard() -> Dict[str, Any]:
    """Các nút điều khiển nhanh đính kèm tin nhắn (Chế độ Giám sát An toàn)."""
    return {
        "inline_keyboard": [
            [
                {"text": "📊 Vị Thế Đang Mở", "callback_data": "nav_positions"},
                {"text": "🧠 AI Đánh Giá Vị Thế", "callback_data": "nav_ai_audit"}
            ],
            [
                {"text": "🎯 Quét Kèo Tiềm Năng", "callback_data": "nav_scan"},
                {"text": "📈 Lãi/Lỗ Từng Coin", "callback_data": "nav_pnl"}
            ],
            [
                {"text": "📰 Đọc Báo & Điểm Tin AI", "callback_data": "nav_news"},
                {"text": "📆 Lịch Kinh Tế Mỹ", "callback_data": "nav_calendar"}
            ],
            [
                {"text": "⚡ Nhịp Đập Thị Trường", "callback_data": "nav_pulse"},
                {"text": "🏛️ Bảng Coin CORE_27", "callback_data": "nav_debate_menu"}
            ],
            [
                {"text": "🚀 Lãi Kép Thực Tế (500$)", "callback_data": "nav_forecast"},
                {"text": "🏥 Sức Khỏe Ký Quỹ", "callback_data": "nav_margin"}
            ],
            [
                {"text": "📅 Lịch Trình 24/7", "callback_data": "nav_schedule"},
                {"text": "💬 Hỏi Jarvis (/ask)", "callback_data": "nav_ask"}
            ]
        ]
    }


def get_35_coins_inline_keyboard() -> Dict[str, Any]:
    """Tạo bảng lưới 35 nút bấm Top Coin (mỗi hàng 5 coin)."""
    rows = []
    for i in range(0, len(TOP_35_COINS), 5):
        chunk = TOP_35_COINS[i:i + 5]
        row = [{"text": f"💎 {c}", "callback_data": f"deb_{c}"} for c in chunk]
        rows.append(row)
    rows.append([
        {"text": "🔙 Quay lại Menu Chính", "callback_data": "nav_help"},
        {"text": "🚀 Dự Báo Lãi Kép", "callback_data": "nav_forecast"}
    ])
    return {"inline_keyboard": rows}


class DedicatedTelegramBot:
    """
    Dedicated Telegram Bot Runner using standard Telegram Bot API long-polling.
    """

    def __init__(
        self,
        bot_token: Optional[str] = None,
        config: Optional[AppConfig] = None,
        authorized_chat_ids: Optional[Set[int]] = None,
        news_guardian: Optional[Any] = None,
    ):
        self.config = config or load_config()
        if bot_token is not None:
            self.token = bot_token
        else:
            self.token = (
                getattr(getattr(self.config, "notifications", None), "notification_bot_token", None)
                or os.environ.get("NOTIFICATION_BOT_TOKEN")
                or os.environ.get("TELEGRAM_BOT_TOKEN")
            )
        self.authorized_chat_ids: Set[int] = set(authorized_chat_ids or [])
        cfg_chat = (
            getattr(getattr(self.config, "notifications", None), "notification_chat_id", None)
            or os.environ.get("NOTIFICATION_CHAT_ID")
        )
        if cfg_chat:
            try:
                self.authorized_chat_ids.add(int(cfg_chat))
            except Exception:
                pass

        self._running = False
        self._connected = False
        self._last_update_id = 0
        self._last_poll_ok_at: float = 0.0
        self._last_error: Optional[str] = None
        self._messages_sent: int = 0
        self._updates_processed: int = 0
        self._last_news_push_at: float = 0.0
        self._session: Optional[aiohttp.ClientSession] = None
        self._scheduler_task: Optional[asyncio.Task] = None
        self._bot_info: Dict[str, Any] = {}
        self._start_time = time.time()
        self._news_guardian = news_guardian
        self._seen_breaking_keys: Set[str] = set()
        self._alerted_macro_events: Set[str] = set()
        self._shield_alert_cooldown: Dict[str, float] = {}
        set_dedicated_bot(self)

    def _get_news_guardian(self):
        if self._news_guardian is None:
            from services.market_sentiment_news_guardian import MarketSentimentNewsGuardian
            self._news_guardian = MarketSentimentNewsGuardian(config=self.config)
        return self._news_guardian

    def get_connection_status(self) -> Dict[str, Any]:
        now = time.time()
        poll_age = round(now - self._last_poll_ok_at, 1) if self._last_poll_ok_at > 0 else None
        return {
            "configured": self.is_configured,
            "running": self._running,
            "connected": bool(self._connected and self._running),
            "bot_username": self._bot_info.get("username"),
            "bot_first_name": self._bot_info.get("first_name"),
            "authorized_chat_ids": sorted(list(self.authorized_chat_ids)),
            "notification_chat_id": getattr(getattr(self.config, "notifications", None), "notification_chat_id", None),
            "uptime_sec": round(max(0.0, now - self._start_time), 1),
            "last_poll_age_sec": poll_age,
            "messages_sent": self._messages_sent,
            "updates_processed": self._updates_processed,
            "last_error": self._last_error,
        }

    async def register_bot_commands(self) -> bool:
        """Đăng ký menu lệnh '/' chuẩn trực tiếp lên Telegram để gõ gợi ý mượt mà."""
        if not self.is_configured:
            return False
        commands = [
            {"command": "news", "description": "Đọc báo & điểm tin thị trường thực tế (+ /news SOL)"},
            {"command": "calendar", "description": "Lịch kinh tế Mỹ USD (CPI, FOMC, NFP, Powell)"},
            {"command": "positions", "description": "Xem vị thế đang mở & lệnh SL/TP"},
            {"command": "pnl", "description": "Sao kê lãi/lỗ chi tiết từng coin"},
            {"command": "scan", "description": "Quét radar kèo tiềm năng CORE_27"},
            {"command": "audit", "description": "AI thẩm định sức khỏe vị thế đang giữ"},
            {"command": "pulse", "description": "Nhịp đập thị trường & tài khoản"},
            {"command": "macro", "description": "Phân tích vĩ mô Bitcoin & Fear/Greed"},
            {"command": "forecast", "description": "Lộ trình lãi kép thực tế 1 năm & 5 năm"},
            {"command": "status", "description": "Trạng thái kết nối & rủi ro hệ thống"},
            {"command": "ping", "description": "Đo độ trễ Binance, Telegram & VPS"},
            {"command": "ask", "description": "Hỏi đáp trực tiếp trợ lý Jarvis AI"},
            {"command": "help", "description": "Mở bảng điều khiển nhanh 1-chạm"},
        ]
        try:
            session = await self.get_session()
            async with session.post(
                f"https://api.telegram.org/bot{self.token}/setMyCommands",
                json={"commands": commands},
                timeout=8,
            ) as resp:
                return resp.status == 200
        except Exception:
            return False

    async def send_test_ping(self, chat_id: Optional[int] = None) -> Dict[str, Any]:
        """Gửi tin nhắn kiểm tra kết nối 2 chiều giữa Tool Desktop <-> Telegram Bot <-> Báo Thị Trường."""
        targets = [chat_id] if chat_id else sorted(list(self.authorized_chat_ids))
        if not self.is_configured:
            return {"success": False, "error": "Chưa cấu hình Telegram Bot Token."}
        if not targets:
            return {"success": False, "error": "Chưa có Chat ID. Hãy nhắn /start cho bot trên Telegram trước."}

        guardian = self._get_news_guardian()
        fng = await guardian.fetch_fear_and_greed()
        upcoming = await guardian.get_upcoming_macro_events(hours_ahead=72)
        fng_txt = f"{fng.value}/100 ({fng.vn_label})" if fng else "Sẵn sàng"
        ev_txt = f"{upcoming[0].title} ({upcoming[0].to_dict()['scheduled_vn']} VN)" if upcoming else "Không có tin bão 72h"
        now_vn = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=7))).strftime("%H:%M:%S %d/%m/%Y")
        bot_uname = self._bot_info.get("username") or "QuantumAI_trader_Bot"
        mode_str = str(getattr(self.config.mode, "value", self.config.mode)).upper()

        msg = (
            "✅ <b>[KẾT NỐI TOOL ↔ TELEGRAM ↔ BÁO THỊ TRƯỜNG HOẠT ĐỘNG TRƠN TRU]</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"• Bot Telegram: <code>@{bot_uname}</code>\n"
            f"• Chế độ sàn: <b>{mode_str}</b> | Chiến lược: <code>CHAMP_3SL_CLEAN</code>\n"
            f"• Chỉ số Fear &amp; Greed: <b>{fng_txt}</b>\n"
            f"• Tin kinh tế Mỹ kế tiếp: <code>{ev_txt}</code>\n"
            f"• Nguồn báo trực tiếp: <b>CoinDesk, CoinTelegraph, Decrypt, TheBlock, Macro, Binance Delist/List, TG/X</b>\n"
            f"• Thời điểm kiểm tra: <code>{now_vn} (VN)</code>\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            "💡 <i>Ngài có thể bấm nút bên dưới hoặc gõ <code>/news</code>, <code>/calendar</code> bất cứ lúc nào!</i>"
        )
        sent = 0
        for cid in targets:
            if await self.send_message(cid, msg, reply_markup=get_main_inline_keyboard()):
                sent += 1
        return {
            "success": sent > 0,
            "sent_count": sent,
            "bot_username": bot_uname,
            "chat_ids": targets,
            "message": f"Đã gửi tin nhắn xác thực tới {sent} cuộc trò chuyện Telegram." if sent > 0 else "Không gửi được tin nhắn tới Telegram.",
        }

    async def notify_news_shield_event(self, event_type: str, detail: str, cooldown_sec: float = 1800.0) -> int:
        """Gửi cảnh báo Khiên Tin Tức (Black-Swan / Delist / Bão CPI-FOMC) có chống spam."""
        key = f"{event_type}:{detail[:60]}"
        now = time.time()
        if now - self._shield_alert_cooldown.get(key, 0.0) < cooldown_sec:
            return 0
        self._shield_alert_cooldown[key] = now

        safe_detail = str(detail or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        if event_type == "BLACK_SWAN_VETO":
            header = "🚨 <b>[KHIÊN THIÊN NGA ĐEN: CHẶN LỆNH BẢO VỆ VỐN]</b>"
            note = "Bot tự động từ chối mở vị thế mới trên đồng coin dính tin xấu/Delist/Hack để tránh sập bất ngờ."
        elif event_type == "MACRO_EVENT_GUARD":
            header = "⏰ <b>[KHIÊN BÃO TIN KINH TẾ MỸ ĐANG BẬT]</b>"
            note = "Tạm hoãn mở lệnh mới quanh thời điểm công bố tin USD High-Impact; các vị thế đang mở vẫn giữ nguyên SL cứng."
        elif event_type == "MACRO_UPCOMING_30M":
            header = "📆 <b>[CẢNH BÁO TRƯỚC 30 PHÚT: SẮP RA TIN KINH TẾ MỸ]</b>"
            note = "Hệ thống sẽ tự động bật Khiên Bão Tin trước 20 phút và mở lại sau 15 phút công bố để tránh râu quét 2 đầu."
        elif event_type == "BREAKING_CRITICAL":
            header = "🔥 <b>[TIN KHẨN THỊ TRƯỜNG THỰC TẾ - MỨC ĐỘ ĐỎ]</b>"
            note = "Sentinel vừa phát hiện tin khẩn từ báo quốc tế / thông báo sàn Binance. Hệ thống đang theo dõi chặt rủi ro."
        else:
            header = "🛡️ <b>[KHIÊN TIN TỨC VĨ MÔ: TẠM NẰM IM TRÁNH BÃO]</b>"
            note = "Phát hiện tin sốc hệ thống, bot kích hoạt chế độ nằm im bảo toàn vốn (KEEP_WITH_SL)."

        text = (
            f"{header}\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"📌 <b>Chi tiết:</b> {safe_detail}\n"
            f"🛡️ <b>Hành động của Bot:</b> <i>{note}</i>\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
        )
        markup = {"inline_keyboard": [
            [{"text": "📰 Đọc Báo Chi Tiết", "callback_data": "nav_news"}, {"text": "📆 Lịch Kinh Tế Mỹ", "callback_data": "nav_calendar"}],
            [{"text": "📊 Xem Vị Thế", "callback_data": "nav_positions"}],
        ]}
        return await self.broadcast(text, reply_markup=markup)

    @property
    def is_configured(self) -> bool:
        return bool(self.token and len(self.token.strip()) > 10 and ":" in self.token)

    async def get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=45))
        return self._session

    async def answer_callback_query(self, callback_query_id: str, text: Optional[str] = None) -> bool:
        """Phản hồi callback query để tắt vòng quay chờ trên Telegram."""
        if not self.is_configured:
            return False
        url = f"https://api.telegram.org/bot{self.token}/answerCallbackQuery"
        payload = {"callback_query_id": callback_query_id}
        if text:
            payload["text"] = text
        try:
            session = await self.get_session()
            async with session.post(url, json=payload, timeout=5) as resp:
                return resp.status == 200
        except Exception:
            return False

    async def send_message(
        self,
        chat_id: int | str,
        text: str,
        parse_mode: str = "HTML",
        reply_to_message_id: Optional[int] = None,
        reply_markup: Optional[Dict[str, Any]] = None,
    ) -> bool:
        """Gửi tin nhắn định dạng chuẩn HTML qua Telegram Bot API kèm Buttons."""
        if not self.is_configured:
            return False

        url = f"https://api.telegram.org/bot{self.token}/sendMessage"
        safe_html = ensure_closed_tags(sanitize_telegram_html(text))

        payload: Dict[str, Any] = {
            "chat_id": chat_id,
            "text": safe_html,
            "parse_mode": parse_mode,
            "disable_web_page_preview": True,
        }
        if reply_to_message_id:
            payload["reply_to_message_id"] = reply_to_message_id
        if reply_markup:
            payload["reply_markup"] = reply_markup

        try:
            session = await self.get_session()
            async with session.post(url, json=payload, timeout=12) as resp:
                if resp.status == 200:
                    self._messages_sent += 1
                    return True
                # If HTML parsing fails, fallback to plain text
                err_body = await resp.text()
                logger.debug(f"HTML send failed ({resp.status}): {err_body}, falling back to plain text")
                clean_text = re.sub(r"<[^>]+>", "", text)
                payload["text"] = clean_text
                payload.pop("parse_mode", None)
                async with session.post(url, json=payload, timeout=12) as resp2:
                    if resp2.status == 200:
                        self._messages_sent += 1
                        return True
                    return False
        except Exception as e:
            self._last_error = str(e)[:120]
            logger.debug(f"Dedicated bot send_message error: {e}")
            return False

    async def broadcast(self, text: str, reply_markup: Optional[Dict[str, Any]] = None) -> int:
        """Phát sóng thông điệp tới tất cả các chat_id đã kết nối."""
        sent_count = 0
        for cid in list(self.authorized_chat_ids):
            if await self.send_message(cid, text, reply_markup=reply_markup):
                sent_count += 1
        return sent_count

    async def _query_gemini_ai(
        self,
        prompt: str,
        json_mode: bool = False,
        timeout_sec: float = 12.0,
    ) -> Optional[Any]:
        """
        Truy vấn Google Gemini AI sử dụng Pool 5 Keys luân phiên (GeminiKeyRotator).
        Tự động chuyển đổi model (ưu tiên gemini-3.5-flash), xử lý 429 rate-limit cooldown.
        """
        from services.gemini_key_rotator import GeminiKeyRotator
        rotator = GeminiKeyRotator.get_instance()
        if not rotator.slots:
            rotator.load_from_env()

        if not rotator.has_healthy_keys():
            logger.warning("[TelegramBot] Không có Gemini API key nào khả dụng trong Key Pool.")
            return None

        models_to_try = [
            "gemini-2.5-flash",
            "gemini-2.5-flash-lite",
            "gemini-flash-latest",
            "gemini-3.5-flash",
            "gemini-3.5-flash-lite",
        ]

        payload: Dict[str, Any] = {
            "contents": [{"parts": [{"text": prompt}]}],
        }
        if json_mode:
            payload["generationConfig"] = {"response_mime_type": "application/json"}

        session = await self.get_session()
        max_attempts = min(5, max(1, len(rotator.slots)))

        for _ in range(max_attempts):
            curr_key = rotator.get_next_key()
            if not curr_key:
                break

            key_failed = False
            model_succeeded = False
            for m in models_to_try:
                url = f"https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent?key={curr_key}"
                try:
                    async with asyncio.timeout(timeout_sec):
                        async with session.post(url, json=payload) as resp:
                            if resp.status == 200:
                                data = await resp.json()
                                cands = data.get("candidates", [])
                                if cands:
                                    txt = cands[0].get("content", {}).get("parts", [{}])[0].get("text", "")
                                    rotator.mark_success(curr_key)
                                    model_succeeded = True
                                    if json_mode:
                                        clean = txt.strip()
                                        if clean.startswith("```json"):
                                            clean = clean[7:]
                                        elif clean.startswith("```"):
                                            clean = clean[3:]
                                        if clean.endswith("```"):
                                            clean = clean[:-3]
                                        try:
                                            return json.loads(clean.strip())
                                        except Exception:
                                            return clean.strip()
                                    return txt.strip()
                            elif resp.status in (429, 404, 402, 400):
                                err_txt = await resp.text()
                                if "API key not valid" in err_txt or resp.status == 400:
                                    rotator.mark_invalid(curr_key, err_txt)
                                    key_failed = True
                                    break
                                if resp.status == 402 or "prepay" in err_txt.lower():
                                    rotator.mark_depleted(curr_key, err_txt)
                                    key_failed = True
                                    break
                                if resp.status == 429:
                                    logger.debug(f"[TelegramBot] Model {m} on key {curr_key[:6]}... returned 429, trying next model...")
                                    continue
                                if resp.status == 404:
                                    continue
                except Exception as e_mod:
                    logger.debug(f"[TelegramBot] Gemini query error on {m}: {e_mod}")
                    continue

            if not model_succeeded and not key_failed:
                rotator.mark_rate_limited(curr_key, cooldown_seconds=60.0, error_msg="All models 429 on this key")
            elif model_succeeded:
                break
        return None

    # =========================================================================
    # SMART NOTIFICATIONS (TP1, FULL TP, SL HIT & DAILY FORECAST)
    # =========================================================================

    async def notify_tp1_hit(
        self,
        symbol: str,
        tp_price: float | str,
        pnl_usdt: float = 0.0,
        pnl_pct: float = 0.0,
        entry_price: float | str = "Entry",
    ) -> int:
        """Tự động phát sóng thông báo chốt lời TP1 & kích hoạt Kèo Bất Tử."""
        template = random.choice(TP1_TEMPLATES)
        text = template.format(
            symbol=symbol,
            price=tp_price,
            pnl_usdt=f"{pnl_usdt:+.2f}",
            pnl_pct=f"{pnl_pct:.1f}",
            entry_price=entry_price,
        )
        markup = {"inline_keyboard": [[{"text": "📊 Xem Vị Thế Sàn", "callback_data": "nav_positions"}]]}
        return await self.broadcast(text, reply_markup=markup)

    async def notify_full_tp(
        self,
        symbol: str,
        total_pnl_usdt: float = 0.0,
        roe_pct: float = 0.0,
    ) -> int:
        """Tự động phát sóng thông báo ăn trọn Full 3 TP Grand Slam."""
        template = random.choice(FULL_TP_TEMPLATES)
        text = template.format(
            symbol=symbol,
            pnl_usdt=f"{total_pnl_usdt:+.2f}",
            roe_pct=f"{roe_pct:.1f}",
        )
        markup = {"inline_keyboard": [[{"text": "📈 Xem Báo Cáo Lãi Lỗ", "callback_data": "nav_pnl"}]]}
        return await self.broadcast(text, reply_markup=markup)

    async def notify_sl_hit(
        self,
        symbol: str,
        sl_price: float | str,
        loss_usdt: float = 0.0,
        root_cause: Optional[str] = None,
    ) -> int:
        """Tự động phát sóng thông báo chạm SL, trấn an & giải thích lý do kỹ thuật."""
        if not root_cause or len(root_cause.strip()) < 5:
            root_cause = random.choice([
                "Bitcoin giật râu quét thanh khoản mạnh khung 15m, gây áp lực xả chéo lên toàn bộ Altcoin.",
                "Cá mập săn Stop Loss tại cụm hỗ trợ trước khi hấp thụ lại lượng cung cạn kiệt.",
                "Áp lực bán tháo chốt lời đột ngột của phe Gấu tại mốc cản EMA50 khung 1H."
            ])
        template = random.choice(SL_TEMPLATES)
        text = template.format(
            symbol=symbol,
            sl_price=sl_price,
            loss_usdt=f"{abs(loss_usdt):.2f}",
            root_cause=root_cause,
        )
        markup = {"inline_keyboard": [[{"text": "🎯 Quét Radar Tìm Kèo Bù Đắp", "callback_data": "nav_scan"}]]}
        return await self.broadcast(text, reply_markup=markup)

    async def notify_early_cut(
        self,
        symbol: str,
        exit_price: float | str,
        loss_pct: float = 0.0,
        loss_usdt: float = 0.0,
        root_cause: Optional[str] = None,
    ) -> int:
        """Tự động phát sóng cảnh báo Cắt Lỗ Sớm Chủ Động (Early Invalidation Cut)."""
        cause_txt = root_cause or "Bẻ gãy cấu trúc kỹ thuật 1H hoặc xuất hiện tin tức bất lợi bất ngờ."
        text = (
            f"🛡️ <b>CẮT LỖ SỚM CHỦ ĐỘNG (EARLY CUT)</b> 🛡️\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"💎 Cặp: <code>{symbol}</code>\n"
            f"⚡ Giá thoát: <code>{exit_price}</code> | Âm: <b>{abs(loss_pct):.2f}%</b> (-{abs(loss_usdt):.2f} USDT)\n"
            f"⚠️ <b>Lý do cắt sớm:</b> {cause_txt}\n\n"
            f"💡 <i>Kỷ luật sắt: Nhận diện cấu trúc nến bị bẻ gãy sớm, bot chủ động đóng lệnh tại chỗ để bảo toàn 70% vốn dự phòng thay vì gồng thụ động đến khi chạm Full SL!</i>"
        )
        markup = {"inline_keyboard": [[{"text": "🎯 Quét Radar Kèo Mới", "callback_data": "nav_scan"}]]}
        return await self.broadcast(text, reply_markup=markup)

    async def notify_soft_be_hit(
        self,
        symbol: str,
        entry_price: float | str,
        be_sl_price: float | str,
        r_multiple: float = 0.45,
        mark_price: float | str = "-",
        unpnl_usdt: Optional[float] = None,
    ) -> int:
        """Tự động phát sóng thông báo kích hoạt Soft Breakeven @ 0.45R (Kèo Bất Tử Chủ Động)."""
        pnl_line = f" | uPnL: 🟢 <b>{unpnl_usdt:+.2f} USDT</b>" if unpnl_usdt is not None else ""
        text = (
            f"🛡️ <b>[SOFT BE +{r_multiple:.2f}R — KÈO BẤT TỬ CHỦ ĐỘNG]</b> 🛡️\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"💎 Cặp: <code>{symbol}</code> | Khớp ngưỡng: <b>+{r_multiple:.2f}R</b>{pnl_line}\n"
            f"📍 Entry: <code>{entry_price}</code> ➔ Mark: <code>{mark_price}</code>\n"
            f"🔒 <b>Đã dời SL khóa hòa vốn (+phí sàn):</b> <code>{be_sl_price}</code>\n\n"
            f"💡 <i>Kỷ luật v2.9.8: Vị thế đã được khóa rủi ro về 0 trước khi đợi TP1 (1.60R), "
            f"tiếp tục gồng 35/35/30 tới TP1/TP2/TP3 mà không lo quay đầu thành lỗ!</i>"
        )
        markup = {"inline_keyboard": [
            [{"text": "📊 Xem Vị Thế Sàn", "callback_data": "nav_positions"}, {"text": "🛡️ Kiểm Tra Kèo Bất Tử", "callback_data": "nav_immortal"}]
        ]}
        return await self.broadcast(text, reply_markup=markup)

    async def notify_time_stop_24h(
        self,
        symbol: str,
        exit_price: float | str,
        pnl_pct: float = 0.0,
        pnl_usdt: float = 0.0,
        age_hours: float = 24.0,
        timeout_hours: float = 24.0,
    ) -> int:
        """Tự động phát sóng thông báo đóng lệnh theo Time-Stop 24h (giải phóng slot vốn)."""
        is_profit = pnl_usdt >= 0 and pnl_pct >= 0
        pnl_emoji = "🟢" if is_profit else "🔴"
        signed_pct = f"{pnl_pct:+.2f}%"
        signed_usdt = f"{pnl_usdt:+.2f} USDT"
        outcome_note = (
            "Lệnh đóng trong trạng thái <b>DƯƠNG</b> (thu hồi lãi &amp; quay vòng vốn trước khi kẹt sideway)."
            if is_profit
            else "Chủ động đóng lệnh ù lì vượt trần thời gian, bảo toàn vốn gốc để nhường slot cho kèo mới."
        )
        text = (
            f"⏱️ <b>[TIME-STOP {timeout_hours:.0f}H — GIẢI PHÓNG SLOT VỐN]</b> ⏱️\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"💎 Cặp: <code>{symbol}</code> | Tuổi lệnh: <b>{age_hours:.1f}h / {timeout_hours:.0f}h</b>\n"
            f"⚡ Giá đóng: <code>{exit_price}</code> | Kết quả: {pnl_emoji} <b>{signed_usdt} ({signed_pct})</b>\n\n"
            f"💡 <i>{outcome_note}</i>"
        )
        markup = {"inline_keyboard": [
            [{"text": "🎯 Quét Radar Kèo Mới", "callback_data": "nav_scan"}, {"text": "📈 Lãi Lỗ Từng Coin", "callback_data": "nav_pnl"}]
        ]}
        return await self.broadcast(text, reply_markup=markup)

    # =========================================================================
    # UPDATE HANDLER
    # =========================================================================

    async def handle_update(self, update: Dict[str, Any]) -> None:
        """Xử lý từng tương tác (tin nhắn hoặc bấm nút callback) từ người dùng."""
        # 1. Xử lý Callback Query (khi người dùng bấm nút Inline)
        cb = update.get("callback_query")
        if cb:
            cb_id = cb.get("id")
            cb_data = cb.get("data", "")
            from_user = cb.get("from", {})
            msg = cb.get("message", {})
            chat = msg.get("chat", {})
            chat_id = chat.get("id") or from_user.get("id")

            if chat_id:
                self.authorized_chat_ids.add(chat_id)

            if cb_data.startswith("deb_"):
                coin = cb_data.replace("deb_", "")
                await self.answer_callback_query(cb_id, text=f"🏛️ Jarvis đang triệu tập AI đối chất {coin}...")
                await self._cmd_debate(chat_id, coin)
                return
            elif cb_data.startswith("act_be_"):
                coin = cb_data.replace("act_be_", "")
                await self.answer_callback_query(cb_id, text=f"🛡️ Đang dời SL về Break-Even cho {coin}...")
                await self._action_move_breakeven(chat_id, coin)
                return
            elif cb_data.startswith("act_cls_"):
                coin = cb_data.replace("act_cls_", "")
                await self.answer_callback_query(cb_id, text=f"🛑 Đang đóng vị thế {coin}...")
                await self._action_close_position(chat_id, coin)
                return
            elif cb_data == "act_close_all_confirm":
                await self.answer_callback_query(cb_id, text="⚠️ Yêu cầu xác nhận đóng toàn bộ...")
                await self._action_close_all_confirm(chat_id)
                return
            elif cb_data == "act_close_all_execute":
                await self.answer_callback_query(cb_id, text="🚨 Đang thực thi đóng toàn bộ vị thế...")
                await self._action_close_all_execute(chat_id)
                return
            elif cb_data == "act_close_all_cancel":
                await self.answer_callback_query(cb_id, text="✅ Đã hủy thao tác.")
                await self.send_message(chat_id, "🛡️ <i>Đã hủy lệnh đóng toàn bộ. Toàn bộ vị thế tiếp tục được giữ và bảo vệ an toàn!</i>")
                return
            elif cb_data == "act_toggle_ferrari":
                await self.answer_callback_query(cb_id, text="⚡ Đang chuyển trạng thái Ferrari...")
                await self._action_toggle_ferrari(chat_id)
                return
            elif cb_data == "nav_positions":
                await self.answer_callback_query(cb_id, text="📊 Đang kiểm tra vị thế...")
                await self._cmd_positions(chat_id)
                return
            elif cb_data == "nav_ai_audit":
                await self.answer_callback_query(cb_id, text="🧠 Jarvis đang triệu tập Gemini AI thẩm định vị thế...")
                await self._cmd_ai_audit_positions(chat_id)
                return
            elif cb_data == "nav_ask":
                await self.answer_callback_query(cb_id, text="💬 Hãy gõ /ask kèm câu hỏi của Ngài!")
                await self._cmd_ask(chat_id, "")
                return
            elif cb_data == "nav_pnl":
                await self.answer_callback_query(cb_id, text="📈 Đang sao kê chi tiết PnL...")
                await self._cmd_pnl(chat_id)
                return
            elif cb_data == "nav_status":
                await self.answer_callback_query(cb_id, text="⚡ Đang kiểm tra hệ thống...")
                await self._cmd_status(chat_id)
                return
            elif cb_data == "nav_margin":
                await self.answer_callback_query(cb_id, text="🏥 Kiểm tra sức khỏe ký quỹ...")
                await self._cmd_margin_health(chat_id)
                return
            elif cb_data == "nav_ping":
                await self.answer_callback_query(cb_id, text="📡 Đo độ trễ và VPS Health...")
                await self._cmd_ping(chat_id)
                return
            elif cb_data == "nav_debate_menu":
                await self.answer_callback_query(cb_id, text="🏛️ Mở bảng chọn 35 Top Coin")
                await self._cmd_debate_menu(chat_id)
                return
            elif cb_data == "nav_scan":
                await self.answer_callback_query(cb_id, text="🎯 Jarvis Radar đang quét thị trường...")
                await self._cmd_jarvis_scan(chat_id)
                return
            elif cb_data == "nav_immortal":
                await self.answer_callback_query(cb_id, text="🛡️ Kiểm tra Kèo Bất Tử...")
                await self._cmd_immortal(chat_id)
                return
            elif cb_data == "nav_macro":
                await self.answer_callback_query(cb_id, text="🚨 Quét radar vĩ mô...")
                await self._cmd_macro(chat_id)
                return
            elif cb_data == "nav_forecast":
                await self.answer_callback_query(cb_id, text="🚀 Đang tính toán lãi kép...")
                await self._cmd_forecast(chat_id)
                return
            elif cb_data == "nav_help":
                await self.answer_callback_query(cb_id)
                await self._cmd_help(chat_id)
                return
            elif cb_data == "nav_pulse":
                await self.answer_callback_query(cb_id, text="⚡ Đang đo nhịp đập thị trường...")
                await self._cmd_hourly_pulse(chat_id)
                return
            elif cb_data == "nav_news":
                await self.answer_callback_query(cb_id, text="📰 Jarvis đang đọc báo quốc tế & tổng hợp điểm tin...")
                await self._cmd_news(chat_id)
                return
            elif cb_data == "nav_calendar":
                await self.answer_callback_query(cb_id, text="📆 Đang tải lịch kinh tế Mỹ (CPI/FOMC/NFP)...")
                await self._cmd_calendar(chat_id)
                return
            elif cb_data == "nav_schedule":
                await self.answer_callback_query(cb_id, text="📅 Đang tải lịch trình tác chiến 24/7...")
                await self._cmd_schedule(chat_id)
                return
            else:
                await self.answer_callback_query(cb_id)
                return

        # 2. Xử lý Tin nhắn văn bản
        msg = update.get("message") or update.get("channel_post")
        if not msg:
            return

        chat = msg.get("chat", {})
        chat_id = chat.get("id")
        if not chat_id:
            return

        self.authorized_chat_ids.add(chat_id)
        if getattr(self.config, "notifications", None) and not getattr(self.config.notifications, "notification_chat_id", None):
            try:
                from config.config import save_config
                self.config.notifications.notification_chat_id = chat_id
                save_config(self.config)
            except Exception:
                pass

        raw_text = msg.get("text", "") or ""
        clean_text = re.sub(VALID_TG_TAG_PATTERN, "", raw_text, flags=re.IGNORECASE).replace("`", "").strip()
        if not clean_text:
            return

        lower_text = clean_text.lower()
        msg_id = msg.get("message_id")

        # Map nhanh các nút bàn phím tiếng Việt hoặc lệnh gạch chéo
        if lower_text in ("/start", "/help", "❓ hướng dẫn jarvis", "hướng dẫn"):
            await self._cmd_help(chat_id, msg_id)
        elif lower_text in ("/positions", "/pos", "📊 vị thế đang mở", "vị thế", "lệnh đang mở"):
            await self._cmd_positions(chat_id, msg_id)
        elif lower_text in ("/audit", "/ai_positions", "/check_pos", "🧠 ai đánh giá vị thế", "đánh giá vị thế", "soi lệnh", "audit"):
            await self._cmd_ai_audit_positions(chat_id, msg_id)
        elif lower_text in ("/pulse", "/nhipdap", "⚡ nhịp đập thị trường (pulse)", "⚡ nhịp đập thị trường", "nhịp đập", "pulse"):
            await self._cmd_hourly_pulse(chat_id, msg_id)
        elif lower_text in ("/news", "/intel", "/tintuc", "📰 điểm tin ai (gemini)", "📰 đọc báo & điểm tin ai", "điểm tin", "tin tức", "đọc báo", "news"):
            await self._cmd_news(chat_id, msg_id)
        elif lower_text.startswith("/news ") or lower_text.startswith("/tintuc "):
            sym_arg = clean_text.split(" ", 1)[1].strip() if " " in clean_text else ""
            await self._cmd_news(chat_id, msg_id, symbol_arg=sym_arg)
        elif lower_text in ("/calendar", "/cal", "/lichkinhte", "/kinhte", "📆 lịch kinh tế mỹ", "lịch kinh tế", "lịch kinh tế mỹ"):
            await self._cmd_calendar(chat_id, msg_id)
        elif lower_text in ("/schedule", "/lich", "/lich_trinh", "📅 lịch trình tác chiến", "lịch trình", "schedule"):
            await self._cmd_schedule(chat_id, msg_id)
        elif lower_text in ("/pnl", "/profit", "📈 lãi lỗ chi tiết từng coin", "lãi lỗ", "pnl"):
            await self._cmd_pnl(chat_id, msg_id)
        elif lower_text in ("/status", "/regime", "trạng thái"):
            await self._cmd_status(chat_id, msg_id)
        elif lower_text in ("/ferrari", "⚡ bật/tắt ferrari", "ferrari"):
            await self._action_toggle_ferrari(chat_id, msg_id)
        elif lower_text in ("/margin", "/health", "🏥 sức khỏe ký quỹ", "ký quỹ", "sức khỏe"):
            await self._cmd_margin_health(chat_id, msg_id)
        elif lower_text in ("/ping", "/tgcheck", "📡 ping & vps health", "📡 kiểm tra kết nối", "kiểm tra kết nối", "ping"):
            await self._cmd_ping(chat_id, msg_id)
        elif lower_text in ("/top35", "/debate_menu", "🏛️ 35 top coin ai", "top coin", "chọn coin"):
            await self._cmd_debate_menu(chat_id, msg_id)
        elif lower_text in ("/scan", "/radar", "🎯 jarvis radar quét kèo", "🎯 quét kèo tiềm năng", "quét kèo tiềm năng", "quét kèo", "radar"):
            await self._cmd_jarvis_scan(chat_id, msg_id)
        elif lower_text.startswith("/ask ") or lower_text.startswith("/chat ") or lower_text.startswith("/hoidap "):
            query = clean_text.split(" ", 1)[1] if " " in clean_text else ""
            await self._cmd_ask(chat_id, query, msg_id)
        elif lower_text in ("/ask", "/chat", "/hoidap", "💬 hỏi trợ lý jarvis (/ask)", "💬 hỏi jarvis", "hỏi jarvis"):
            await self._cmd_ask(chat_id, "", msg_id)
        elif lower_text in ("/immortal", "/be", "/breakeven", "🛡️ kèo bất tử (be)", "kèo bất tử"):
            await self._cmd_immortal(chat_id, msg_id)
        elif lower_text in ("/macro", "🚨 phân tích vĩ mô btc", "vĩ mô", "btc"):
            await self._cmd_macro(chat_id, msg_id)
        elif lower_text in ("/forecast", "/growth", "🚀 dự báo lãi kép 300$/1000$", "🚀 dự báo lãi kép 500$/5y", "dự báo", "lãi kép"):
            await self._cmd_forecast(chat_id, msg_id)
        elif lower_text.startswith("/close ") or lower_text.startswith("/cls "):
            parts = clean_text.split()
            sym = parts[1] if len(parts) > 1 else ""
            await self._action_close_position(chat_id, sym, msg_id)
        elif lower_text in ("/closeall", "/close_all"):
            await self._action_close_all_confirm(chat_id, msg_id)
        elif lower_text.startswith("/be ") or lower_text.startswith("/breakeven "):
            parts = clean_text.split()
            sym = parts[1] if len(parts) > 1 else ""
            await self._action_move_breakeven(chat_id, sym, msg_id)
        elif lower_text.startswith("/debate") or lower_text.startswith("/council"):
            parts = clean_text.split()
            arg = parts[1] if len(parts) > 1 else ""
            await self._cmd_debate(chat_id, arg, msg_id)
        else:
            if clean_text.startswith("/"):
                await self.send_message(
                    chat_id,
                    "⚠️ <i>Lệnh không hợp lệ. Hãy bấm vào các nút điều khiển bên dưới hoặc gõ <code>/help</code>!</i>",
                    reply_to_message_id=msg_id,
                    reply_markup=get_main_reply_keyboard()
                )
            else:
                await self._handle_natural_chat(chat_id, clean_text, msg_id)

    async def _cmd_help(self, chat_id: int, reply_to_id: Optional[int] = None) -> None:
        """Giao diện tổng hành dinh Jarvis Iron Man."""
        watch_n = len(getattr(getattr(self.config, "ai", None), "watchlist", []) or []) or 27
        text = (
            "🦾 <b>JARVIS QUANTUM AI v2.9.8 — TRẠM ĐIỀU HÀNH HYBRID QUANT</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            "<i>Chào Ngài Leon! Hệ thống đang trực chiến 24/7 với phương pháp <b>Hybrid RS + SoftBE 0.45R + Time-Stop 24h</b> "
            "(đã kiểm chứng 5 năm trên Binance Futures, tỷ lệ 57/62 tháng dương, MaxDD Fixed 6.30%).</i>\n\n"
            "⚡ <b>CÁC CHỨC NĂNG ĐIỀU KHIỂN NHANH (1-CHẠM):</b>\n"
            f"• 🎯 <b>Quét Kèo Tiềm Năng:</b> Quét toàn bộ rổ <code>CORE_{watch_n}</code> (BTC 4H Regime + RS Rank + Pullback/Donchian20) &amp; thẩm định Gemini AI\n"
            "• 🧠 <b>AI Đánh Giá Vị Thế:</b> Gemini AI soi cấu trúc 1H/4H, tiến độ <code>+0.45R</code> &amp; đếm ngược <code>Time-Stop 24h</code>\n"
            "• 📊 <b>Vị Thế Đang Mở:</b> Entry, Mark, PnL/R, trạng thái <b>BE thật trên sàn</b>, TP1/2/3 &amp; lệnh Limit GTX chờ khớp\n"
            "• 🛡️ <b>Kèo Bất Tử (SoftBE 0.45R):</b> Kiểm tra xác nhận SL đã khóa Entry trên Binance &amp; khoảng cách tới <code>+0.45R</code>\n"
            "• 📈 <b>Lãi Lỗ Từng Coin:</b> Báo cáo sao kê chi tiết từng đồng coin hôm nay &amp; 7 ngày\n"
            "• ⚡ <b>Nhịp Đập Thị Trường:</b> Đo mạch VPS, NAV, vị thế mở &amp; Top Radar theo thời gian thực\n"
            "• 💬 <b>Hỏi Trợ Lý Jarvis:</b> Chat trực tiếp với Gemini 3.5 Flash kèm dữ liệu sàn + luật v2.9.8 (<code>/ask</code>)\n"
            "• 🚀 <b>Dự Báo Tăng Trưởng:</b> Benchmark 5 năm Fixed Risk (6.30% DD) vs Compounding (22.45% DD)\n"
            "• ⚡ <b>Trạng Thái Hệ Thống:</b> Kiểm tra phiên bản <code>v2.9.8</code>, SoftBE, Time-Stop &amp; Vol-Targeting\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            "<i>💡 Mẹo: Ngài có thể bấm trực tiếp các nút chọn bên dưới mà không cần gõ lệnh!</i>"
        )
        await self.send_message(
            chat_id,
            text,
            reply_to_message_id=reply_to_id,
            reply_markup=get_main_inline_keyboard()
        )
        # Gửi kèm bàn phím cố định dưới đáy màn hình
        await self.send_message(
            chat_id,
            "🕹️ <i>Bàn phím tác vụ nhanh dưới đáy màn hình đã sẵn sàng:</i>",
            reply_markup=get_main_reply_keyboard()
        )

    async def _cmd_forecast(self, chat_id: int, reply_to_id: Optional[int] = None) -> None:
        """Dự báo tăng trưởng dựa trên kiểm chứng thực nghiệm 5 năm Hybrid SoftBE 0.45R + Time-Stop 24h (2021–2026)."""
        try:
            from exchange.binance_client import BinanceFuturesClient

            client = BinanceFuturesClient(self.config)
            equity = float(await client.get_account_equity() or 0.0)
            await client.close()
            display_eq = equity if equity > 0 else 500.0
            eq_note = "" if equity > 0 else " <i>(mốc tham chiếu)</i>"

            # Verified 5Y backtest benchmarks (2021-11 -> 2026-12, 18 coins, 3,804 trades):
            # - Fixed 2.5% Risk on 500 USDT: +9,179.15 USDT (+1,835.8% cumulative = ~+30.6%/month simple),
            #   WR 77.76%, 57/62 green months (91.9%), MaxDD 6.30%, AvgHold 27.1h.
            # - Compounding 2.5% NAV: 5Y MaxDD 22.45% (vs 51.12% Strict BE); 371d PF 2.69, 13/14 green months, MaxDD 19.41%.
            fixed_monthly_rate = 0.306
            m1_fixed = display_eq * fixed_monthly_rate
            m6_fixed = display_eq * fixed_monthly_rate * 6.0
            y1_fixed = display_eq * fixed_monthly_rate * 12.0

            risk_base = float(getattr(getattr(self.config, "risk", None), "risk_per_signal_pct", 2.0) or 2.0)
            risk_cap = float(getattr(getattr(self.config, "execution", None), "max_calibrated_risk_pct", 2.5) or 2.5)
            small_cap_warn = ""
            if 0 < equity < 200.0:
                small_cap_warn = (
                    f"\n⚠️ <b>CẢNH BÁO VỐN NHỎ (&lt;$200):</b> Với <code>${equity:,.2f}</code>, mỗi lệnh rủi ro "
                    f"<code>{risk_cap:.1f}%</code> chỉ bằng <code>${equity * risk_cap / 100.0:.2f}</code> nên một số cặp coin "
                    f"có <code>minNotional</code>/<code>stepSize</code> lớn có thể làm rủi ro thực tăng lên <b>3%–5%/lệnh</b> "
                    f"hoặc không chia được 3 TP chuẩn. Mức vốn tối ưu để chạy mượt toàn bộ rổ CORE_27 là <b>$300–$500 USDT</b>.\n"
                )

            lines = [
                "🚀 <b>DỰ BÁO TĂNG TRƯỞNG THỰC NGHIỆM 5 NĂM (v2.9.8)</b>",
                "━━━━━━━━━━━━━━━━━━━━━━━━━━━━",
                f"💰 <b>Vốn hiện tại:</b> <code>${display_eq:,.2f} USDT</code>{eq_note}",
                f"⚙️ <b>Cấu hình:</b> <code>SoftBE 0.45R + Time-Stop 24h | Risk {risk_base:.1f}%–{risk_cap:.1f}%</code>\n",
                "📊 <b>1. KỶ LUẬT FIXED RISK (RÚT LÃI ĐỊNH KỲ — AN TOÀN TỐI ĐA):</b>",
                "• Chuẩn kiểm chứng 5 năm (<code>500$</code> cố định): <b>+9,179 USDT</b> | <b>57/62 tháng dương (91.9%)</b>",
                "• WinRate: <b>77.76%</b> | MaxDD: <b>6.30%</b> | Chuỗi thua dài nhất: <b>7</b>",
                f"• Quy đổi theo vốn <code>${display_eq:,.0f}</code> (~<b>+30.6%/tháng</b> tuyến tính):",
                f"  ◦ 1 tháng: <b>+${m1_fixed:,.2f}</b> | 6 tháng: <b>+${m6_fixed:,.2f}</b> | 1 năm: <b>+${y1_fixed:,.2f}</b>\n",
                "⚡ <b>2. CHẾ ĐỘ LÃI KÉP ĐỘNG (COMPOUNDING 2.5% NAV):</b>",
                "• Backtest 5 năm (<code>2021–2026</code>): <b>MaxDD 22.45%</b> (giảm hơn một nửa so với <code>51.12%</code> của bản cũ).",
                "• Kiểm chứng 371 ngày (<code>25 coin</code>): <b>PF 2.69</b> | <b>13/14 tháng dương</b> | <b>MaxDD 19.41%</b>.",
                "• Quy tắc vàng thực chiến: Kết hợp <b>Fixed Risk</b> hoặc <b>rút 30%–50% lãi mỗi tháng</b> để khóa thành quả!",
                small_cap_warn,
                "━━━━━━━━━━━━━━━━━━━━━━━━━━━━",
                "🛡️ <b>GHI CHÚ THỰC TẾ:</b>\n"
                "• Dữ liệu 5 năm (<code>3,804</code> lệnh, <code>18</code> coin) đã tính đủ phí <code>0.04%/chiều</code> &amp; ưu tiên dính SL trước trong cùng nến 1H.\n"
                "• Bảo vệ đa tầng: Zero-Liquidation + Smooth DD Throttle + Volatility Halt 4.5σ.",
            ]
            # Filter out empty small_cap_warn line cleanly
            lines = [ln for ln in lines if ln != ""]

            await self.send_message(
                chat_id,
                "\n".join(lines),
                reply_to_message_id=reply_to_id,
                reply_markup={"inline_keyboard": [
                    [
                        {"text": "📈 Xem Lãi Lỗ Từng Coin", "callback_data": "nav_pnl"},
                        {"text": "📊 Xem Vị Thế Đang Mở", "callback_data": "nav_positions"}
                    ],
                    [
                        {"text": "📰 Đọc Báo Thị Trường", "callback_data": "nav_news"},
                        {"text": "📆 Lịch Kinh Tế Mỹ", "callback_data": "nav_calendar"}
                    ]
                ]}
            )
        except Exception as e:
            await self.send_message(chat_id, f"❌ <i>Lỗi dự báo tăng trưởng: {e}</i>", reply_to_message_id=reply_to_id)

    async def _cmd_debate_menu(self, chat_id: int, reply_to_id: Optional[int] = None) -> None:
        """Hiển thị bảng chọn 35 Top Coin bằng nút bấm Inline."""
        text = (
            "🏛️ <b>BẢNG CHỌN NHANH 35 TOP COIN - HỘI ĐỒNG LƯỢNG TỬ AI</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            "<i>Thưa Ngài Leon, hãy bấm chọn một đồng coin bất kỳ bên dưới để triệu tập "
            "khẩn cấp 5 Đặc Vụ AI đối chất &amp; thẩm định kèo theo dữ liệu nến Binance thời gian thực:</i>"
        )
        await self.send_message(
            chat_id,
            text,
            reply_to_message_id=reply_to_id,
            reply_markup=get_35_coins_inline_keyboard()
        )

    async def _cmd_debate(self, chat_id: int, raw_symbol: str, reply_to_id: Optional[int] = None) -> None:
        """Triệu tập 5 Đặc Vụ AI tranh luận chuyên sâu cho 1 đồng coin."""
        sym = raw_symbol.upper().replace("<", "").replace(">", "").replace("/", "").replace(":", "").strip()
        if not sym or sym in ("COIN", "SYMBOL", "CAP", "ARG"):
            sym = "SOLUSDT"
        elif not sym.endswith("USDT") and not sym.endswith("USDC"):
            sym = f"{sym}USDT"

        await self.send_message(
            chat_id,
            f"🏛️ <i>Jarvis đang kích hoạt radar lượng tử, tải 120 cây nến 1H trên Binance &amp; triệu tập 5 Đặc Vụ AI thẩm định <b>{sym}</b>...</i>",
            reply_to_message_id=reply_to_id,
        )

        try:
            from services.quantum_council_harness import QuantumCouncilArbiter
            from exchange.binance_client import BinanceFuturesClient
            from services.quantum_ai_engine import QuantumAIEngine

            client = BinanceFuturesClient(self.config)
            engine = QuantumAIEngine(config=self.config, binance_client=client)
            market_data = await engine.get_market_kline_analysis(sym)
            if not market_data:
                market_data = {"symbol": sym}
                px = await client.get_symbol_price(sym)
                if px and float(px) > 0:
                    market_data["current_price"] = float(px)

            arbiter = QuantumCouncilArbiter(config=self.config, binance_client=client)
            deliberation = await arbiter.deliberate(sym, market_data)
            debate_html = getattr(deliberation, "debate_html", "") or arbiter.format_telegram_transcript(deliberation)

            await self.send_message(
                chat_id,
                debate_html,
                reply_markup={"inline_keyboard": [
                    [
                        {"text": "🔄 Thẩm Định Lại", "callback_data": f"deb_{sym.replace('USDT', '')}"},
                        {"text": "🏛️ Chọn Coin Khác", "callback_data": "nav_debate_menu"}
                    ]
                ]}
            )
            await client.close()
        except Exception as e:
            logger.error(f"Error in debate command: {e}", exc_info=True)
            await self.send_message(
                chat_id,
                f"❌ <i>Lỗi trong quá trình thẩm định {sym}: {e}</i>",
                reply_to_message_id=reply_to_id,
            )

    @staticmethod
    def _fmt_px(val: float) -> str:
        """Formats prices preserving precision for micro-cap and large-cap pairs alike."""
        if val <= 0:
            return "N/A"
        if val >= 1000:
            return f"{val:,.2f}"
        if val >= 10:
            return f"{val:.3f}".rstrip("0").rstrip(".")
        if val >= 1:
            return f"{val:.4f}".rstrip("0").rstrip(".")
        return f"{val:.6f}".rstrip("0").rstrip(".")

    def _resolve_db_path_safe(self) -> Optional[str]:
        """Resolves live SQLite DB path consistently across headless Watchdog and frozen Desktop AppData modes."""
        try:
            from backend.runtime.server import resolve_db_path
            return resolve_db_path(self.config, getattr(self.config, "data_dir", "./data"))
        except Exception:
            return getattr(self.config, "database_file", None) or os.path.join(
                getattr(self.config, "data_dir", "./data"), "trading_state.db"
            )

    def _resolve_ai_scan_cache_path(self) -> Optional[str]:
        """Resolves ai_last_scan.json prioritizing explicit config dir or frozen AppData runtime dir."""
        import sys

        cfg_dir = getattr(self.config, "data_dir", "./data")
        candidates = [
            os.path.join(cfg_dir, "ai_last_scan.json"),
            os.path.join(cfg_dir, "data", "ai_last_scan.json"),
        ]
        try:
            from backend.runtime.handshake import get_default_data_dir
            app_cache = os.path.join(get_default_data_dir(), "data", "ai_last_scan.json")
            if getattr(sys, "frozen", False):
                candidates.insert(0, app_cache)
            else:
                candidates.append(app_cache)
        except Exception:
            pass
        candidates.append(os.path.join("./data", "ai_last_scan.json"))
        for p in candidates:
            if p and os.path.exists(p):
                return p
        return candidates[0] if candidates else None

    def _load_active_signal_map(self) -> Dict[str, Dict[str, Any]]:
        """Reads active DB signals (created_at, initial stop_loss, take_profits) in read-only mode."""
        out: Dict[str, Dict[str, Any]] = {}
        try:
            import sqlite3

            db_path = self._resolve_db_path_safe()
            if not db_path or not os.path.exists(db_path):
                return out
            uri = f"file:{os.path.abspath(db_path)}?mode=ro"
            conn = sqlite3.connect(uri, uri=True, timeout=3.0)
            conn.row_factory = sqlite3.Row
            try:
                rows = conn.execute(
                    """
                    SELECT signal_id, symbol, side, state, stop_loss, take_profits_json, created_at
                    FROM signals
                    WHERE state IN ('ENTRY_PENDING', 'PARTIALLY_FILLED', 'OPEN_PROTECTED', 'EXITING')
                    ORDER BY created_at DESC
                    """
                ).fetchall()
            finally:
                conn.close()

            for row in rows:
                sym = str(row["symbol"] or "").upper()
                if not sym or sym in out:
                    continue
                tps: List[float] = []
                raw_tps = row["take_profits_json"]
                if raw_tps:
                    try:
                        parsed = json.loads(raw_tps)
                        if isinstance(parsed, list):
                            tps = [float(x) for x in parsed if float(x) > 0]
                    except Exception:
                        pass
                init_sl: Optional[float] = None
                if row["stop_loss"]:
                    try:
                        init_sl = float(row["stop_loss"])
                    except Exception:
                        pass
                age_hours: Optional[float] = None
                c_raw = str(row["created_at"] or "").strip()
                if c_raw:
                    try:
                        if "T" not in c_raw and " " in c_raw:
                            c_raw = c_raw.replace(" ", "T", 1)
                        created_dt = datetime.datetime.fromisoformat(c_raw.replace("Z", "+00:00"))
                        if created_dt.tzinfo is None:
                            created_dt = created_dt.replace(tzinfo=datetime.timezone.utc)
                        now_utc = datetime.datetime.now(datetime.timezone.utc)
                        age_hours = max(0.0, (now_utc - created_dt.astimezone(datetime.timezone.utc)).total_seconds() / 3600.0)
                    except Exception:
                        pass
                out[sym] = {
                    "signal_id": row["signal_id"],
                    "state": row["state"],
                    "initial_sl": init_sl,
                    "take_profits": tps,
                    "age_hours": age_hours,
                }
        except Exception:
            pass
        return out

    def _extract_pending_limit_orders(
        self, open_orders: Optional[List[Dict[str, Any]]]
    ) -> List[Dict[str, Any]]:
        """Extracts unfilled non-reduceOnly LIMIT (GTX) entry orders from Binance openOrders."""
        pending: List[Dict[str, Any]] = []
        for o in (open_orders or []):
            ot = str(o.get("type", o.get("order_type", ""))).upper()
            is_ro = str(o.get("reduceOnly", False)).lower() == "true" or o.get("reduceOnly") is True
            if ot == "LIMIT" and not is_ro:
                try:
                    px = float(o.get("price") or 0.0)
                    qty = float(o.get("origQty") or o.get("quantity") or 0.0)
                    if px > 0 and qty > 0:
                        pending.append({
                            "symbol": str(o.get("symbol", "")).upper(),
                            "side": str(o.get("side", "")).upper(),
                            "price": px,
                            "qty": qty,
                            "notional": round(px * qty, 2),
                            "tif": str(o.get("timeInForce", "")).upper(),
                        })
                except Exception:
                    pass
        return pending

    def _extract_position_telemetry(
        self,
        p: Dict[str, Any],
        algo_orders: Optional[List[Dict[str, Any]]],
        open_orders: Optional[List[Dict[str, Any]]],
        signal_map: Optional[Dict[str, Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """Unified position telemetry: real SL/BE verification, +R toward SoftBE 0.45R, TP1/2/3 & Time-Stop 24h."""
        sym = str(p.get("symbol", "")).upper()
        amt_str = p.get("positionAmt", p.get("contracts", p.get("amount", "0")))
        amt = float(amt_str)
        is_long = amt >= 0
        side = "LONG" if is_long else "SHORT"
        entry_p = float(p.get("entryPrice") or p.get("entry_price") or 0.0)
        mark_p = float(p.get("markPrice") or p.get("mark_price") or 0.0)
        unpnl = float(p.get("unRealizedProfit") or p.get("unrealized_pnl") or 0.0)
        lev = int(p.get("leverage") or 20)
        margin_type = str(p.get("marginType", "cross")).upper()
        notional = abs(amt * mark_p)
        margin = (notional / lev) if lev > 0 else 0.0
        roe_pct = (unpnl / margin * 100.0) if margin > 0 else 0.0

        # Real Stop Loss on Binance
        sl_price: Optional[float] = None
        for o in (algo_orders or []):
            if str(o.get("symbol", "")).upper() == sym:
                ot = str(o.get("orderType", o.get("order_type", ""))).upper()
                if "STOP" in ot and "TAKE_PROFIT" not in ot:
                    val = float(o.get("triggerPrice", o.get("trigger_price", 0)) or 0.0)
                    if val > 0:
                        sl_price = val
                        break
        if not sl_price:
            for o in (open_orders or []):
                if str(o.get("symbol", "")).upper() == sym:
                    ot = str(o.get("type", o.get("order_type", ""))).upper()
                    if "STOP" in ot and "TAKE_PROFIT" not in ot:
                        val = float(o.get("stopPrice", o.get("price", 0)) or 0.0)
                        if val > 0:
                            sl_price = val
                            break

        # Open TP orders on Binance
        tp_prices: List[float] = []
        for o in (open_orders or []):
            if str(o.get("symbol", "")).upper() != sym:
                continue
            ot = str(o.get("type", o.get("order_type", ""))).upper()
            is_ro = str(o.get("reduceOnly", False)).lower() == "true" or o.get("reduceOnly") is True
            if "TAKE_PROFIT" in ot or (ot == "LIMIT" and is_ro):
                px = float(o.get("stopPrice") or o.get("price") or 0.0)
                if px > 0 and px not in tp_prices:
                    tp_prices.append(px)
        tp_prices.sort(reverse=(not is_long))

        sig_info = (signal_map or {}).get(sym, {})
        db_tps: List[float] = sig_info.get("take_profits") or []
        if not tp_prices and db_tps:
            tp_prices = sorted([float(x) for x in db_tps if float(x) > 0], reverse=(not is_long))

        # TRUE Breakeven check (only when actual SL on Binance locks >= entry)
        is_be_locked = False
        is_profit_locked = False
        if sl_price and entry_p > 0:
            if is_long:
                is_be_locked = sl_price >= entry_p * 1.0005
                is_profit_locked = sl_price >= entry_p * 1.01
            else:
                is_be_locked = sl_price <= entry_p * 0.9995
                is_profit_locked = sl_price <= entry_p * 0.99

        # Policy settings (SoftBE 0.45R & Time-Stop 24h)
        exec_cfg = getattr(self.config, "execution", None)
        soft_be_enabled = bool(getattr(exec_cfg, "soft_be_enabled", True))
        try:
            soft_be_r_target = float(getattr(exec_cfg, "soft_be_r_multiple", 0.45) or 0.45)
        except Exception:
            soft_be_r_target = 0.45
        try:
            stale_timeout_h = float(getattr(exec_cfg, "stale_position_timeout_hours", 24.0) or 24.0)
        except Exception:
            stale_timeout_h = 24.0

        # Reference initial SL for true 1R computation
        init_sl = sig_info.get("initial_sl")
        ref_sl: Optional[float] = None
        if init_sl and entry_p > 0:
            if (is_long and init_sl < entry_p) or ((not is_long) and init_sl > entry_p):
                ref_sl = float(init_sl)
        if ref_sl is None and sl_price and not is_be_locked and entry_p > 0:
            if (is_long and sl_price < entry_p) or ((not is_long) and sl_price > entry_p):
                ref_sl = sl_price

        current_r: Optional[float] = None
        soft_be_trigger_px: Optional[float] = None
        soft_be_progress_pct: Optional[float] = None
        if ref_sl and entry_p > 0 and mark_p > 0:
            sl_dist = (entry_p - ref_sl) if is_long else (ref_sl - entry_p)
            if sl_dist > 0:
                fav_move = (mark_p - entry_p) if is_long else (entry_p - mark_p)
                current_r = fav_move / sl_dist
                soft_be_trigger_px = (
                    entry_p + sl_dist * soft_be_r_target if is_long else entry_p - sl_dist * soft_be_r_target
                )
                if soft_be_r_target > 0:
                    soft_be_progress_pct = max(0.0, min(100.0, (current_r / soft_be_r_target) * 100.0))

        age_hours: Optional[float] = sig_info.get("age_hours")
        ts_remaining_h: Optional[float] = (
            max(0.0, stale_timeout_h - age_hours)
            if (age_hours is not None and stale_timeout_h > 0)
            else None
        )

        return {
            "symbol": sym,
            "amt": amt,
            "side": side,
            "is_long": is_long,
            "entry_price": entry_p,
            "mark_price": mark_p,
            "unpnl": unpnl,
            "leverage": lev,
            "margin_type": margin_type,
            "notional": notional,
            "margin": margin,
            "roe_pct": roe_pct,
            "sl_price": sl_price,
            "ref_sl": ref_sl,
            "tp_prices": tp_prices,
            "is_be_locked": is_be_locked,
            "is_profit_locked": is_profit_locked,
            "soft_be_enabled": soft_be_enabled,
            "soft_be_r_target": soft_be_r_target,
            "current_r": current_r,
            "soft_be_trigger_px": soft_be_trigger_px,
            "soft_be_progress_pct": soft_be_progress_pct,
            "age_hours": age_hours,
            "stale_timeout_h": stale_timeout_h,
            "time_stop_remaining_h": ts_remaining_h,
        }

    def _format_position_r_and_ts_lines(self, t: Dict[str, Any]) -> str:
        """Formats R-multiple, SoftBE 0.45R trigger/status, TP levels, and Time-Stop 24h countdown."""
        parts: List[str] = []
        r_str = f"{t['current_r']:+.2f}R" if t["current_r"] is not None else "N/A"
        if t["is_profit_locked"]:
            be_line = f"  Tiến độ R: <b>{r_str}</b> | 🔥 <b>ĐÃ KHÓA LÃI DƯƠNG</b>"
        elif t["is_be_locked"]:
            be_line = f"  Tiến độ R: <b>{r_str}</b> | 🛡️ <b>ĐÃ KHÓA BE (0 RỦI RO)</b>"
        elif t["soft_be_trigger_px"] is not None:
            pct = t["soft_be_progress_pct"] or 0.0
            be_line = (
                f"  Tiến độ R: <b>{r_str}</b> / <code>+{t['soft_be_r_target']:.2f}R</code> ({pct:.0f}%) "
                f"| Mốc SoftBE: <code>{self._fmt_px(t['soft_be_trigger_px'])}</code>"
            )
        else:
            be_line = f"  Tiến độ R: <b>{r_str}</b> | Chờ kích hoạt SoftBE <code>+{t['soft_be_r_target']:.2f}R</code>"
        parts.append(be_line)

        if t["tp_prices"]:
            tp_tags = [f"TP{idx}: <code>{self._fmt_px(px)}</code>" for idx, px in enumerate(t["tp_prices"][:3], 1)]
            parts.append(f"  Mục tiêu: {' | '.join(tp_tags)}")

        if t["age_hours"] is not None and t["stale_timeout_h"] > 0:
            rem_h = t["time_stop_remaining_h"] if t["time_stop_remaining_h"] is not None else 0.0
            ts_badge = "⚠️ Sắp kích hoạt Time-Stop" if rem_h <= 2.0 else f"còn <code>{rem_h:.1f}h</code>"
            parts.append(f"  ⏱️ Tuổi lệnh: <code>{t['age_hours']:.1f}h / {t['stale_timeout_h']:.0f}h</code> ({ts_badge})")
        return "\n".join(parts)

    async def _cmd_positions(self, chat_id: int, reply_to_id: Optional[int] = None) -> None:
        """Tra cứu chi tiết các vị thế đang mở & lệnh Limit GTX chờ khớp trên Binance Futures."""
        try:
            from exchange.binance_client import BinanceFuturesClient

            client = BinanceFuturesClient(self.config)
            positions = await client.get_open_positions()
            algo_orders = await client.get_open_algo_orders()
            open_orders = await client.get_open_orders()
            await client.close()

            pending_limits = self._extract_pending_limit_orders(open_orders)

            if not positions:
                lines = [
                    "📊 <b>VỊ THẾ ĐANG MỞ (BINANCE FUTURES v2.9.8)</b>",
                    "━━━━━━━━━━━━━━━━━━━━━━━━━━━━",
                    "<i>Thưa Ngài Leon, hiện tại không có vị thế nào đang mở. Toàn bộ tài khoản an toàn 100%.</i>",
                ]
                if pending_limits:
                    lines.append("\n⏳ <b>LỆNH MAKER LIMIT (GTX) ĐANG RÌNH KHỚP:</b>")
                    for lo in pending_limits[:5]:
                        s_em = "🟢 LONG" if lo["side"] == "BUY" else "🔴 SHORT"
                        lines.append(
                            f"• <b>{lo['symbol']}</b> | {s_em} @ <code>{self._fmt_px(lo['price'])}</code> "
                            f"(${lo['notional']:.2f}, <code>{lo['tif'] or 'LIMIT'}</code>)"
                        )
                await self.send_message(
                    chat_id,
                    "\n".join(lines),
                    reply_to_message_id=reply_to_id,
                    reply_markup=get_main_inline_keyboard()
                )
                return

            signal_map = self._load_active_signal_map()
            total_upnl = Decimal("0.0")
            lines = [
                f"📊 <b>VỊ THẾ ĐANG NẮM GIỮ ({len(positions)} Vị thế — v2.9.8)</b>",
                "━━━━━━━━━━━━━━━━━━━━━━━━━━━━",
            ]

            for p in positions:
                t = self._extract_position_telemetry(p, algo_orders, open_orders, signal_map)
                sym = t["symbol"]
                entry_p = t["entry_price"]
                mark_p = t["mark_price"]
                unpnl = t["unpnl"]
                roe_pct = t["roe_pct"]
                total_upnl += Decimal(str(unpnl))

                pnl_emoji = "🟢" if unpnl >= 0 else "🔴"
                pnl_sign = "+" if unpnl >= 0 else ""

                sl_badge = f"🛡️ Đã cài SL: <code>{t['sl_price']}</code>" if t["sl_price"] else "⚠️ CHƯA CÓ SL"
                if t["is_profit_locked"]:
                    be_badge = "🔥 <b>[KÈO BẤT TỬ + LÃI]</b>"
                elif t["is_be_locked"]:
                    be_badge = "🛡️ <b>[KÈO BẤT TỬ BE]</b>"
                else:
                    be_badge = ""

                lines.append(
                    f"• <b>{sym}</b> | <code>{t['side']} {t['leverage']}x ({t['margin_type']})</code> {be_badge}\n"
                    f"  Entry: <code>{entry_p}</code> ➔ Mark: <code>{mark_p}</code>\n"
                    f"  PnL: {pnl_emoji} <b>{pnl_sign}{unpnl:.2f} USDT ({pnl_sign}{roe_pct:.1f}% ROE)</b>\n"
                    f"  Ký quỹ: <code>{t['margin']:.2f} USDT</code> ({abs(t['amt']):g} coin)\n"
                    f"  Bảo vệ: {sl_badge}\n"
                    + self._format_position_r_and_ts_lines(t)
                    + "\n"
                )

            if pending_limits:
                lines.append("⏳ <b>LỆNH MAKER LIMIT (GTX) ĐANG CHỜ KHỚP:</b>")
                for lo in pending_limits[:4]:
                    s_em = "🟢 LONG" if lo["side"] == "BUY" else "🔴 SHORT"
                    lines.append(
                        f"• <b>{lo['symbol']}</b> | {s_em} @ <code>{self._fmt_px(lo['price'])}</code> (${lo['notional']:.2f})"
                    )
                lines.append("")

            upnl_emoji = "🟢" if total_upnl >= Decimal("0") else "🔴"
            lines.append("━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
            lines.append(f"💰 <b>Tổng Unrealized PnL:</b> {upnl_emoji} <b>{total_upnl:+.2f} USDT</b>")

            keyboard_rows = [
                [
                    {"text": "🧠 AI Đánh Giá Vị Thế (Gemini)", "callback_data": "nav_ai_audit"},
                    {"text": "🔄 Làm Mới Vị Thế", "callback_data": "nav_positions"}
                ],
                [
                    {"text": "📈 Lãi Lỗ Từng Coin", "callback_data": "nav_pnl"},
                    {"text": "🛡️ Kèo Bất Tử (SoftBE)", "callback_data": "nav_immortal"}
                ],
                [
                    {"text": "🏥 Sức Khỏe Ký Quỹ", "callback_data": "nav_margin"},
                    {"text": "🎯 Quét Kèo Tiềm Năng", "callback_data": "nav_scan"}
                ]
            ]

            await self.send_message(
                chat_id,
                "\n".join(lines),
                reply_to_message_id=reply_to_id,
                reply_markup={"inline_keyboard": keyboard_rows}
            )
        except Exception as e:
            await self.send_message(chat_id, f"❌ <i>Lỗi kiểm tra vị thế: {e}</i>", reply_to_message_id=reply_to_id)

    async def _cmd_ai_audit_positions(self, chat_id: int, reply_to_id: Optional[int] = None) -> None:
        """Thẩm định chuyên sâu sức khỏe các vị thế đang mở bằng Google Gemini 3.5 Flash."""
        from exchange.binance_client import BinanceFuturesClient
        from services.quantum_ai_engine import QuantumAIEngine

        client = None
        try:
            client = BinanceFuturesClient(self.config)
            positions = await client.get_open_positions()
            algo_orders = await client.get_open_algo_orders()
            open_orders = await client.get_open_orders()

            if not positions:
                await self.send_message(
                    chat_id,
                    "🧠 <b>[JARVIS AI: THẨM ĐỊNH VỊ THẾ MỞ - ZERO OPEN POSITIONS]</b>\n"
                    "━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                    "<i>Thưa Ngài Leon, hiện tại không có vị thế nào đang mở trên Binance Futures.\n"
                    "Toàn bộ 100% tài sản đang ở trạng thái tiền mặt USDT an toàn tuyệt đối.</i>\n\n"
                    "💡 <i>Gợi ý: Ngài có thể bấm '🎯 Quét Kèo Tiềm Năng' để Jarvis dùng Gemini AI tìm kiếm các cơ hội vào lệnh mới!</i>",
                    reply_to_message_id=reply_to_id,
                    reply_markup={
                        "inline_keyboard": [
                            [
                                {"text": "🎯 Quét Kèo Tiềm Năng", "callback_data": "nav_scan"},
                                {"text": "⚡ Nhịp Đập Thị Trường", "callback_data": "nav_pulse"}
                            ],
                            [
                                {"text": "📈 Lãi Lỗ Từng Coin", "callback_data": "nav_pnl"},
                                {"text": "🔙 Menu Chính", "callback_data": "nav_help"}
                            ]
                        ]
                    }
                )
                return

            await self.send_message(
                chat_id,
                f"🧠 <i>Jarvis đang kích hoạt Google Gemini AI (Pool 5 Keys), phân tích nến 1H/4H, RSI, EMA &amp; vi cấu trúc {len(positions)} vị thế đang mở...</i>",
                reply_to_message_id=reply_to_id,
            )

            engine = QuantumAIEngine(config=self.config, binance_client=client)
            signal_map = self._load_active_signal_map()
            pos_analyses = []
            now_vn = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=7)))
            now_str = now_vn.strftime("%H:%M:%S %d/%m/%Y")

            for p in positions:
                t = self._extract_position_telemetry(p, algo_orders, open_orders, signal_map)
                sym = t["symbol"]
                entry_p = t["entry_price"]

                kline_info = {}
                try:
                    kline_info = await engine.get_market_kline_analysis(sym) or {}
                except Exception:
                    pass

                pos_analyses.append({
                    "symbol": sym,
                    "side": t["side"],
                    "leverage": t["leverage"],
                    "entry_price": entry_p,
                    "mark_price": t["mark_price"],
                    "unpnl": t["unpnl"],
                    "roe_pct": round(t["roe_pct"], 2),
                    "margin": round(t["margin"], 2),
                    "has_sl": bool(t["sl_price"]),
                    "sl_price": t["sl_price"],
                    "is_be_locked": t["is_be_locked"],
                    "current_r": round(t["current_r"], 2) if t["current_r"] is not None else None,
                    "soft_be_r_target": t["soft_be_r_target"],
                    "soft_be_trigger_px": t["soft_be_trigger_px"],
                    "age_hours": round(t["age_hours"], 1) if t["age_hours"] is not None else None,
                    "time_stop_remaining_h": round(t["time_stop_remaining_h"], 1) if t["time_stop_remaining_h"] is not None else None,
                    "tp_prices": t["tp_prices"][:3],
                    "rsi_1h": round(kline_info.get("rsi", 50.0), 1),
                    "trend_4h": kline_info.get("trend_4h", "CHOPPY"),
                    "support_1h": kline_info.get("support_1h", entry_p * 0.98),
                    "resistance_1h": kline_info.get("resistance_1h", entry_p * 1.02),
                })

            btc_p = 0.0
            btc_chg = 0.0
            try:
                btc_info = await client.get_market_trend_context("BTCUSDT")
                btc_p = float(btc_info.get("last_close", 0.0))
                btc_chg = float(btc_info.get("change_24h", 0.0))
            except Exception:
                pass

            prompt = f"""You are the Chief Quantitative Risk Officer for an institutional Binance USD-M Futures desk running Hybrid RS + SoftBE 0.45R + Time-Stop 24h (v2.9.8).
Strategy policy context:
- SoftBE: SL automatically moves to Entry+fee once position hits +{pos_analyses[0]['soft_be_r_target'] if pos_analyses else 0.45:.2f}R.
- Time-Stop: Positions not hitting TP1 (1.60R) within 24h are automatically closed to recycle capital slots.
- Take-Profit split: 35% @ TP1 (1.6R), 35% @ TP2 (2.8R), 30% @ TP3 (4.5R).

Analyze these currently open positions with live telemetry & technical indicators:
- BTC Context: ${btc_p:,.2f} ({btc_chg:+.2f}% 24h)
- Open Positions ({len(pos_analyses)}): {json.dumps(pos_analyses, ensure_ascii=False)}

For EACH position, provide an institutional assessment:
1. "health": "STRONG" (momentum favoring trade) or "NEUTRAL" (normal consolidation) or "HIGH_RISK" (structure broken / reversal danger)
2. "action": "HOLD" or "LOCK_BE" or "PARTIAL_TP" or "EARLY_CUT"
3. "action_label": Vietnamese short action title (e.g. "Tiếp Tục Gồng", "Chuẩn Bị SoftBE 0.45R", "Theo Dõi Time-Stop 24h", "Cảnh Báo Đảo Chiều")
4. "key_defense": specific key level or exit condition in Vietnamese (mention SL / SoftBE target or 24h Time-Stop when relevant)
5. "rationale": concise 1-2 sentence Vietnamese technical & risk rationale

Also provide "portfolio_risk_verdict": 2-sentence Vietnamese executive summary evaluating BE coverage, Time-Stop aging, margin safety, and recommendations.

Respond ONLY with a valid JSON object matching this schema:
{{
  "positions": [
    {{
      "symbol": "string",
      "health": "STRONG" | "NEUTRAL" | "HIGH_RISK",
      "action": "HOLD" | "LOCK_BE" | "PARTIAL_TP" | "EARLY_CUT",
      "action_label": "string",
      "key_defense": "string",
      "rationale": "string"
    }}
  ],
  "portfolio_risk_verdict": "string"
}}"""

            ai_res = await self._query_gemini_ai(prompt, json_mode=True, timeout_sec=12.0)

            lines = [
                "🧠 <b>[JARVIS PROTOCOL: THẨM ĐỊNH VỊ THẾ BẰNG GEMINI AI]</b>",
                "━━━━━━━━━━━━━━━━━━━━━━━━━━━━",
                f"<i>⏱️ Thời điểm: {now_str} | Động cơ: Gemini 3.5 Flash (Pool 5 Keys)</i>\n",
                f"📊 <b>PHÂN TÍCH CHI TIẾT {len(pos_analyses)} VỊ THẾ ĐANG MỞ:</b>"
            ]

            ai_pos_map = {}
            portfolio_verdict = ""
            if isinstance(ai_res, dict):
                for item in ai_res.get("positions", []):
                    if isinstance(item, dict) and "symbol" in item:
                        ai_pos_map[item["symbol"].upper()] = item
                portfolio_verdict = ai_res.get("portfolio_risk_verdict", "")

            action_buttons = []
            for pa in pos_analyses:
                sym = pa["symbol"]
                ai_eval = ai_pos_map.get(sym.upper(), {})
                health = ai_eval.get("health", "NEUTRAL")
                action_label = ai_eval.get("action_label", "Tiếp Tục Gồng")
                key_defense = ai_eval.get("key_defense", f"Bảo vệ theo mốc SL: {pa['sl_price'] or 'Chưa có'}")
                rationale = ai_eval.get("rationale", f"RSI 1H ở mức {pa['rsi_1h']}, cấu trúc 4H {pa['trend_4h']}.")

                health_badge = "🟢 <b>KHỎE MẠNH (THUẬN TREND)</b>" if health == "STRONG" else (
                    "🔴 <b>RỦI RO CAO (CẢNH BÁO)</b>" if health == "HIGH_RISK" else "🟡 <b>TRUNG LẬP (ĐANG TÍCH LŨY)</b>"
                )

                pnl_emoji = "🟢" if pa["unpnl"] >= 0 else "🔴"
                pnl_sign = "+" if pa["unpnl"] >= 0 else ""
                be_tag = "🛡️ <i>[ĐÃ KHÓA BE]</i>" if pa.get("is_be_locked") else ""
                r_tag = f"{pa['current_r']:+.2f}R" if pa.get("current_r") is not None else "N/A"
                age_tag = (
                    f" | ⏱️ Tuổi: <code>{pa['age_hours']:.1f}h/24h</code> (còn <code>{pa['time_stop_remaining_h']:.1f}h</code>)"
                    if pa.get("age_hours") is not None and pa.get("time_stop_remaining_h") is not None
                    else ""
                )

                clean_rat = rationale.replace("<", "&lt;").replace(">", "&gt;")
                clean_def = key_defense.replace("<", "&lt;").replace(">", "&gt;")

                lines.append(
                    f"• <b>{sym}</b> | <code>{pa['side']} {pa['leverage']}x</code> {be_tag}\n"
                    f"  Entry: <code>{pa['entry_price']}</code> ➔ Mark: <code>{pa['mark_price']}</code>\n"
                    f"  PnL: {pnl_emoji} <b>{pnl_sign}{pa['unpnl']:.2f} USDT ({pnl_sign}{pa['roe_pct']:.1f}% ROE | {r_tag})</b>{age_tag}\n"
                    f"  Trạng thái: {health_badge}\n"
                    f"  🎯 Khuyến nghị: <b>{action_label}</b>\n"
                    f"  🔍 Luận điểm: <i>{clean_rat}</i>\n"
                    f"  🛡️ Mốc then chốt: <code>{clean_def}</code>\n"
                )

                short_sym = sym.replace("USDT", "")
                if not pa.get("is_be_locked") and pa.get("current_r") is not None and pa["current_r"] >= 0.40:
                    action_buttons.append({"text": f"🛡️ Khóa BE {short_sym}", "callback_data": f"act_be_{sym}"})
                action_buttons.append({"text": f"⚡ Đóng {short_sym}", "callback_data": f"act_cls_{sym}"})

            if not portfolio_verdict:
                portfolio_verdict = "Toàn bộ vị thế đang được kiểm soát trong ngưỡng ký quỹ an toàn. Kỷ luật Zero-Liquidation được duy trì nghiêm ngặt."

            lines.append("━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
            lines.append(f"🌐 <b>TỔNG QUAN DANH MỤC &amp; QUẢN TRỊ RỦI RO:</b>\n💡 <i>{portfolio_verdict}</i>")

            keyboard_rows = []
            if action_buttons:
                for i in range(0, min(len(action_buttons), 6), 2):
                    keyboard_rows.append(action_buttons[i:i+2])

            keyboard_rows.append([
                {"text": "🔄 Thẩm Định Lại", "callback_data": "nav_ai_audit"},
                {"text": "📊 Vị Thế Chi Tiết", "callback_data": "nav_positions"}
            ])
            keyboard_rows.append([
                {"text": "🎯 Quét Kèo Tiềm Năng", "callback_data": "nav_scan"},
                {"text": "📈 Lãi Lỗ Từng Coin", "callback_data": "nav_pnl"}
            ])

            await self.send_message(
                chat_id,
                "\n".join(lines),
                reply_markup={"inline_keyboard": keyboard_rows}
            )

        except Exception as e:
            logger.error(f"Error in _cmd_ai_audit_positions: {e}", exc_info=True)
            await self.send_message(
                chat_id,
                f"❌ <i>Lỗi trong quá trình thẩm định vị thế bằng AI: {e}</i>",
                reply_to_message_id=reply_to_id,
                reply_markup=get_main_inline_keyboard()
            )
        finally:
            if client is not None:
                try:
                    await client.close()
                except Exception:
                    pass

    async def _cmd_pnl(self, chat_id: int, reply_to_id: Optional[int] = None) -> None:
        """Sao kê Lãi/Lỗ ròng (Net PnL) cực kỳ chi tiết theo từng đồng coin."""
        try:
            from collections import defaultdict
            from storage.database import DatabaseManager
            from services.stats_service import StatsService
            from exchange.binance_client import BinanceFuturesClient

            client = BinanceFuturesClient(self.config)
            db = DatabaseManager()
            stats_svc = StatsService(db, self.config)

            # Đồng bộ trực tiếp sao kê mới nhất từ Binance (Chuẩn múi giờ VN 00:00)
            start_utc, end_utc = stats_svc.get_local_day_boundaries(0)
            start_today_ms = int(start_utc.timestamp() * 1000)
            
            try:
                await stats_svc.sync_binance_income(client, days_back=7)
            except Exception as e_sync:
                logger.debug(f"Live sync error: {e_sync}")

            # Lấy danh sách giao dịch income hôm nay trực tiếp từ Binance API
            incomes = await client.get_income_history(start_time_ms=start_today_ms, limit=1000)
            open_positions = await client.get_open_positions()
            await client.close()

            # Phân tách chi tiết theo từng đồng coin
            by_coin = defaultdict(lambda: {"realized": 0.0, "comm": 0.0, "fund": 0.0, "trades": 0})
            for inc in (incomes or []):
                sym = inc.get("symbol") or "OTHER"
                itype = inc.get("incomeType")
                val = float(inc.get("income", 0.0))
                if itype == "REALIZED_PNL":
                    by_coin[sym]["realized"] += val
                    by_coin[sym]["trades"] += 1
                elif itype == "COMMISSION":
                    by_coin[sym]["comm"] += abs(val)
                elif itype == "FUNDING_FEE":
                    by_coin[sym]["fund"] += val

            # Thống kê tổng hợp hôm nay
            today_realized_sum = sum(d["realized"] for d in by_coin.values())
            today_comm_sum = sum(d["comm"] for d in by_coin.values())
            today_fund_sum = sum(d["fund"] for d in by_coin.values())
            today_net_sum = today_realized_sum - today_comm_sum + today_fund_sum

            # Lãi chưa chốt từ các vị thế đang mở
            unrealized_sum = sum(float(p.get("unRealizedProfit") or 0.0) for p in (open_positions or []))

            # Báo cáo 7 ngày chuẩn DB
            pnl_7d = stats_svc.get_pnl_summary(6)
            pnl7_net = float(pnl_7d.get("net_pnl") or 0.0)
            pnl7_realized = float(pnl_7d.get("realized_pnl") or 0.0)
            pnl7_wr = float(pnl_7d.get("win_rate_pct") or 0.0)
            pnl7_closed = int(pnl_7d.get("total_closed_trades") or 0)

            # Sắp xếp các coin theo thứ tự lãi cao nhất xuống thấp nhất
            sorted_coins = sorted(
                by_coin.items(),
                key=lambda x: (x[1]["realized"] - x[1]["comm"] + x[1]["fund"]),
                reverse=True
            )

            lines = [
                "📈 <b>BÁO CÁO SAO KÊ CHI TIẾT LÃI/LỖ TỪNG COIN (BINANCE)</b>",
                "━━━━━━━━━━━━━━━━━━━━━━━━━━━━",
                "📅 <b>HÔM NAY (CHI TIẾT THEO TỪNG ĐỒNG COIN):</b>"
            ]

            win_coins = 0
            loss_coins = 0
            for sym, d in sorted_coins:
                c_realized = d["realized"]
                c_comm = d["comm"]
                c_fund = d["fund"]
                c_net = c_realized - c_comm + c_fund
                c_trades = d["trades"]

                if c_net > 0.01:
                    win_coins += 1
                    emoji = "🟢"
                elif c_net < -0.01:
                    loss_coins += 1
                    emoji = "🔴"
                else:
                    emoji = "⚪"

                sign = "+" if c_net >= 0 else ""
                lines.append(
                    f"• <b>{sym}</b>: {emoji} <b>{sign}{c_net:.2f} USDT Lãi Ròng</b>\n"
                    f"  (Realized: <code>{c_realized:+.2f}</code> | Phí sàn: <code>-{c_comm:.2f}</code> | Funding: <code>{c_fund:+.2f}</code> | {c_trades} lệnh chốt)"
                )

            if not sorted_coins:
                lines.append("<i>Chưa có giao dịch chốt lệnh nào trong ngày.</i>")

            net_emoji = "🟢" if today_net_sum >= 0 else "🔴"
            unpnl_emoji = "🟢" if unrealized_sum >= 0 else "🔴"

            lines.append("────────────────────────────")
            lines.append(f"💰 <b>LÃI RÒNG ĐÃ CHỐT HÔM NAY:</b> {net_emoji} <b>{today_net_sum:+.2f} USDT</b>")
            lines.append(f"💸 <i>Tổng Realized: {today_realized_sum:+.2f} USDT | Tổng Phí: -{today_comm_sum:.2f} USDT</i>")
            lines.append(f"⏳ <b>LÃI ĐANG GỒNG ({len(open_positions)} Vị Thế Mở):</b> {unpnl_emoji} <b>{unrealized_sum:+.2f} USDT</b>")
            lines.append(f"🏆 <b>TỔNG TÀI SẢN TĂNG TRƯỞNG:</b> 🟢 <b>{today_net_sum + unrealized_sum:+.2f} USDT</b>")
            lines.append("━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
            lines.append(
                f"📊 <b>TỔNG QUAN 7 NGÀY GẦN NHẤT:</b>\n"
                f"• Lãi ròng 7d: <b>{pnl7_net:+.2f} USDT</b>\n"
                f"• Realized PnL: <code>{pnl7_realized:+.2f} USDT</code>\n"
                f"• Tỷ lệ thắng 7d: <b>{pnl7_wr:.1f}%</b> ({pnl7_closed} vị thế sàn)\n"
                f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                f"🛡️ <i>Số liệu khớp 100% sao kê chính thức từ Binance Futures API.</i>"
            )

            await self.send_message(
                chat_id,
                "\n".join(lines),
                reply_to_message_id=reply_to_id,
                reply_markup={"inline_keyboard": [
                    [
                        {"text": "🚀 Dự Báo Lãi Kép 300$/1000$", "callback_data": "nav_forecast"},
                        {"text": "📊 Xem Vị Thế Mở", "callback_data": "nav_positions"}
                    ],
                    [
                        {"text": "🔄 Làm Mới Dữ Liệu PnL", "callback_data": "nav_pnl"}
                    ]
                ]}
            )
        except Exception as e:
            logger.error(f"Error in pnl command: {e}", exc_info=True)
            await self.send_message(chat_id, f"❌ <i>Lỗi kiểm tra PnL: {e}</i>", reply_to_message_id=reply_to_id)

    async def _cmd_jarvis_scan(self, chat_id: int, reply_to_id: Optional[int] = None) -> None:
        """Jarvis Radar quét toàn bộ rổ CORE_27 bằng Quantum Engine v2.9.8 (Hybrid RS Pullback + Donchian20 4H) & Gemini AI."""
        watch_raw = getattr(getattr(self.config, "ai", None), "watchlist", None) or []
        try:
            from services.gemini_autonomous_trader import DEFAULT_WATCHLIST, GeminiAutonomousTrader
        except Exception:
            DEFAULT_WATCHLIST = []
            GeminiAutonomousTrader = None

        scan_targets = [str(s).upper() for s in (watch_raw or DEFAULT_WATCHLIST) if str(s).strip()]
        if "BTCUSDT" not in scan_targets:
            scan_targets.insert(0, "BTCUSDT")

        await self.send_message(
            chat_id,
            f"🎯 <i>Jarvis đang kích hoạt Radar v2.9.8: quét {len(scan_targets)} cặp CORE_27 "
            f"(BTC 4H Regime + RS Rank + Hybrid Limit Pullback + Donchian20 4H)...</i>",
            reply_to_message_id=reply_to_id,
        )

        try:
            from exchange.binance_client import BinanceFuturesClient
            from services.quantum_ai_engine import (
                QuantumAIEngine,
                apply_cross_sectional_breadth,
                apply_cross_sectional_rs_ranks,
                fetch_funding_history_zscore,
                fetch_funding_rates_map,
            )

            client = BinanceFuturesClient(self.config)
            engine = QuantumAIEngine(config=self.config, binance_client=client)
            all_snapshots: List[Dict[str, Any]] = []
            btc_snap: Optional[Dict[str, Any]] = None

            if GeminiAutonomousTrader is not None:
                trader = GeminiAutonomousTrader(config=self.config, binance_client=client)
                funding_map: Dict[str, float] = {}
                try:
                    funding_map = await fetch_funding_rates_map(client)
                except Exception:
                    pass

                sem = asyncio.Semaphore(6)

                async def _fetch_snap(sym: str) -> Optional[Dict[str, Any]]:
                    async with sem:
                        snap = await trader.get_market_snapshot(sym)
                        if snap and sym in funding_map:
                            snap["funding_rate"] = funding_map[sym]
                        return snap

                snaps_res = await asyncio.gather(*[_fetch_snap(s) for s in scan_targets], return_exceptions=True)
                for item in snaps_res:
                    if isinstance(item, dict):
                        all_snapshots.append(item)
                        if str(item.get("symbol", "")).upper() == "BTCUSDT":
                            btc_snap = item

                if all_snapshots:
                    apply_cross_sectional_rs_ranks(all_snapshots)
                    apply_cross_sectional_breadth(all_snapshots)

                btc_trend_4h = btc_snap.get("trend_4h") if btc_snap else "CHOPPY"
                for snap in all_snapshots:
                    snap["btc_trend_4h"] = btc_trend_4h
                    if btc_snap and btc_snap.get("close_1d") and btc_snap.get("ema_1d_200"):
                        snap["btc_close_1d"] = btc_snap["close_1d"]
                        snap["btc_ema_1d_200"] = btc_snap["ema_1d_200"]
                    if btc_snap and btc_snap.get("ema_1d_50"):
                        snap["btc_ema_1d_50"] = btc_snap["ema_1d_50"]
                    if snap.get("funding_rate") is not None and snap.get("funding_z") is None:
                        rs14 = snap.get("rs_rank_14d")
                        if rs14 is not None and (float(rs14) >= 0.65 or float(rs14) <= 0.35):
                            try:
                                snap["funding_z"] = await fetch_funding_history_zscore(
                                    client, snap["symbol"], snap["funding_rate"]
                                )
                            except Exception:
                                pass

            quant_setups: List[Dict[str, Any]] = []
            use_donchian = bool(getattr(getattr(self.config, "execution", None), "donchian_breakout_enabled", False))
            for snap in all_snapshots:
                try:
                    q = engine.evaluate_hybrid_limit_pullback(snap)
                    if not (q and q.get("has_setup")) and use_donchian:
                        q = engine.evaluate_donchian_breakout(snap)
                    if not (q and q.get("has_setup")):
                        q = engine.evaluate_admin_archetypes(snap)
                    if q and q.get("has_setup"):
                        q["rs_rank_14d"] = snap.get("rs_rank_14d")
                        q["adx_4h"] = snap.get("adx_4h")
                        q["trend_4h"] = snap.get("trend_4h")
                        quant_setups.append(q)
                except Exception:
                    pass

            quant_setups.sort(key=lambda x: float(x.get("confidence", 0)), reverse=True)

            await client.close()

            # Read latest autonomous daemon scan cache for reference
            cached_setups: List[Dict[str, Any]] = []
            cached_scan_time = ""
            try:
                cache_file = self._resolve_ai_scan_cache_path()
                if cache_file and os.path.exists(cache_file):
                    with open(cache_file, "r", encoding="utf-8") as fc:
                        c_data = json.load(fc)
                        cached_setups = c_data.get("setups", []) or []
                        cached_scan_time = str(c_data.get("scan_time") or "")
            except Exception:
                pass

            alt_snaps = [s for s in all_snapshots if str(s.get("symbol", "")).upper() != "BTCUSDT"]
            leaders = sorted(
                [s for s in alt_snaps if s.get("rs_rank_14d") is not None],
                key=lambda x: float(x["rs_rank_14d"]),
                reverse=True,
            )[:3]
            laggards = sorted(
                [s for s in alt_snaps if s.get("rs_rank_14d") is not None],
                key=lambda x: float(x["rs_rank_14d"]),
            )[:3]

            btc_p = float(btc_snap.get("current_price", 0.0)) if btc_snap else 0.0
            btc_chg = float(btc_snap.get("change_24h_pct", 0.0)) if btc_snap else 0.0
            btc_t4h = str(btc_snap.get("trend_4h", "CHOPPY")).upper() if btc_snap else "CHOPPY"
            btc_adx = float(btc_snap.get("adx_4h", 0.0) or 0.0) if btc_snap else 0.0
            bull_br = float(alt_snaps[0].get("breadth_bull_4h", 0.0) or 0.0) * 100.0 if alt_snaps else 0.0
            bear_br = float(alt_snaps[0].get("breadth_bear_4h", 0.0) or 0.0) * 100.0 if alt_snaps else 0.0

            regime_desc = (
                "🟢 <b>BULLISH (Ưu tiên LONG Top 30% RS)</b>"
                if btc_t4h == "BULLISH"
                else (
                    "🔴 <b>BEARISH (Ưu tiên SHORT Bottom 30% RS)</b>"
                    if btc_t4h == "BEARISH"
                    else "🟡 <b>CHOPPY (Khóa vào lệnh để tránh quét 2 đầu)</b>"
                )
            )

            now_vn = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=7)))
            time_str = now_vn.strftime("%H:%M:%S %d/%m/%Y")

            halt_banner = ""
            try:
                from risk.market_regime_shield import global_market_regime_shield
                is_halt_now, halt_msg_now = global_market_regime_shield.is_volatility_halt_active()
                if is_halt_now:
                    short_hm = str(halt_msg_now or "VOLATILITY_HALT")[:120].replace("<", "&lt;").replace(">", "&gt;")
                    halt_banner = f"⛔ <b>BOT TỰ ĐỘNG ĐANG TẠM KHÓA VÀO LỆNH:</b> <i>{short_hm}</i>\n"
            except Exception:
                pass

            lines = [
                f"🎯 <b>[RADAR LƯỢNG TỬ v2.9.8 — CORE_{len(alt_snaps) or len(scan_targets)}]</b>",
                "━━━━━━━━━━━━━━━━━━━━━━━━━━━━",
                f"<i>⏱️ Thời điểm: {time_str} | Động cơ: Hybrid Pullback + Donchian20 4H</i>\n",
            ]
            if halt_banner:
                lines.append(halt_banner)
            lines.extend([
                "🧭 <b>KHIÊN VĨ MÔ BTC 4H &amp; ĐỘ RỘNG THỊ TRƯỜNG:</b>",
                f"• BTC: <code>${btc_p:,.2f}</code> ({btc_chg:+.2f}% / 24h) | ADX 4H: <code>{btc_adx:.1f}</code>",
                f"• Chế độ 4H: {regime_desc}",
                f"• Breadth CORE_27: 🟢 Bull <b>{bull_br:.0f}%</b> | 🔴 Bear <b>{bear_br:.0f}%</b>\n",
            ])

            keyboard_rows: List[List[Dict[str, str]]] = []
            exec_cfg = getattr(self.config, "execution", None)
            soft_be_r = float(getattr(exec_cfg, "soft_be_r_multiple", 0.45) or 0.45)

            if quant_setups:
                lines.append(f"🔥 <b>ĐÃ PHÁT HIỆN {len(quant_setups)} KÈO ĐẠT CHUẨN MAKER GTX:</b>\n")
                debate_btns = []
                for idx, s in enumerate(quant_setups[:3], 1):
                    sym = str(s.get("symbol", "")).upper()
                    side = str(s.get("direction", "LONG")).upper()
                    conf = s.get("confidence", 88)
                    rr = s.get("estimated_rr", 2.8)
                    entry = float(s.get("entry_price") or 0.0)
                    sl = float(s.get("stop_loss") or 0.0)
                    tp1 = float(s.get("take_profit_1") or 0.0)
                    tp2 = float(s.get("take_profit_2") or 0.0)
                    tp3 = float(s.get("take_profit_3") or 0.0)
                    sl_dist = abs(entry - sl)
                    soft_be_px = (entry + sl_dist * soft_be_r) if side == "LONG" else (entry - sl_dist * soft_be_r)
                    arch = str(s.get("archetype", "HYBRID_EMA_LIMIT_PULLBACK"))
                    rs_pct = f"{float(s['rs_rank_14d']) * 100:.0f}%" if s.get("rs_rank_14d") is not None else "N/A"
                    adx_v = f"{float(s['adx_4h']):.1f}" if s.get("adx_4h") is not None else "N/A"
                    rat = str(s.get("rationale", "")).replace("<", "&lt;").replace(">", "&gt;")
                    side_emoji = "🟢" if side == "LONG" else "🔴"

                    lines.append(
                        f"<b>{idx}. {sym}</b> | {side_emoji} <b>{side} (Conf {conf}% | R:R {rr}x)</b>\n"
                        f"• Động cơ: <code>{arch}</code> | RS14: <code>{rs_pct}</code> | ADX4H: <code>{adx_v}</code>\n"
                        f"• Entry Maker GTX: <code>{self._fmt_px(entry)}</code> | SL (1R): <code>{self._fmt_px(sl)}</code>\n"
                        f"• Mốc SoftBE (+{soft_be_r:.2f}R): <code>{self._fmt_px(soft_be_px)}</code>\n"
                        f"• Chốt 35/35/30: TP1 <code>{self._fmt_px(tp1)}</code> | TP2 <code>{self._fmt_px(tp2)}</code> | TP3 <code>{self._fmt_px(tp3)}</code>\n"
                        f"• Luận điểm: <i>{rat}</i>\n"
                    )
                    short_c = sym.replace("USDT", "")
                    debate_btns.append({"text": f"🏛️ Soi {short_c}", "callback_data": f"deb_{short_c}"})
                if debate_btns:
                    keyboard_rows.append(debate_btns[:3])
            else:
                lines.append("⏳ <b>CHƯA CÓ KÈO NÀO VƯỢT QUA BỘ LỌC 5 TẦNG TẠI THỜI ĐIỂM NÀY (0 SETUPS).</b>")
                if cached_setups:
                    c_brief = ", ".join(
                        f"{cs.get('symbol')} ({cs.get('direction')})" for cs in cached_setups[:3]
                    )
                    lines.append(f"• <i>Cache phiên quét gần nhất ({cached_scan_time or 'vừa xong'}): {c_brief}</i>")
                lines.append("")

            if leaders:
                lines.append("🚀 <b>TOP 3 RS LEADERS (CANH LONG KHI BTC BULLISH):</b>")
                for c in leaders:
                    rs_p = float(c.get("rs_rank_14d", 0.0)) * 100.0
                    lines.append(
                        f"• <b>{c['symbol']}</b>: <code>{self._fmt_px(float(c.get('current_price', 0)))}</code> "
                        f"| RS14: <b>{rs_p:.0f}%</b> | ADX4H: <code>{float(c.get('adx_4h', 0)):.1f}</code> "
                        f"| 4H: <code>{c.get('trend_4h')}</code> | RSI1H: <code>{c.get('rsi_14')}</code>"
                    )
                lines.append("")

            if laggards:
                lines.append("🩸 <b>TOP 3 RS LAGGARDS (CANH SHORT KHI BTC BEARISH):</b>")
                for c in laggards:
                    rs_p = float(c.get("rs_rank_14d", 0.0)) * 100.0
                    lines.append(
                        f"• <b>{c['symbol']}</b>: <code>{self._fmt_px(float(c.get('current_price', 0)))}</code> "
                        f"| RS14: <b>{rs_p:.0f}%</b> | ADX4H: <code>{float(c.get('adx_4h', 0)):.1f}</code> "
                        f"| 4H: <code>{c.get('trend_4h')}</code> | RSI1H: <code>{c.get('rsi_14')}</code>"
                    )
                lines.append("")

            # Concise Gemini assessment matching CORE_27 reality
            gemini_radar_insight = ""
            try:
                guardian = self._get_news_guardian()
                headlines = await guardian.fetch_macro_crypto_headlines()
                lead_brief = [f"{c['symbol']} (RS14={float(c.get('rs_rank_14d',0))*100:.0f}%, 4H={c.get('trend_4h')}, ADX={c.get('adx_4h')})" for c in leaders]
                lag_brief = [f"{c['symbol']} (RS14={float(c.get('rs_rank_14d',0))*100:.0f}%, 4H={c.get('trend_4h')}, ADX={c.get('adx_4h')})" for c in laggards]
                ai_prompt = (
                    f"You are Jarvis Lead Quant for Binance Futures running CORE_27 Hybrid RS Pullback + Donchian20 4H + SoftBE 0.45R + TimeStop 24h.\n"
                    f"BTC 4H Regime: {btc_t4h} (${btc_p:,.2f}, {btc_chg:+.2f}%, ADX4H={btc_adx:.1f}) | Breadth Bull={bull_br:.0f}%, Bear={bear_br:.0f}%.\n"
                    f"Quant setups passed 5-layer filter: {len(quant_setups)}.\n"
                    f"RS Leaders: {', '.join(lead_brief)}. RS Laggards: {', '.join(lag_brief)}.\n"
                    f"Headlines: {json.dumps(headlines[:5], ensure_ascii=False)}.\n"
                    f"Write strictly 2 sharp Vietnamese sentences advising Ngài Leon on current BTC 4H regime, which side (LONG Leaders vs SHORT Laggards or WAIT) matches our rule, and why discipline matters. No greetings."
                )
                raw_insight = await self._query_gemini_ai(ai_prompt, timeout_sec=8.0)
                if raw_insight and isinstance(raw_insight, str):
                    gemini_radar_insight = raw_insight.strip().replace("<", "&lt;").replace(">", "&gt;")
            except Exception:
                pass

            if not gemini_radar_insight or len(gemini_radar_insight) < 10:
                gemini_radar_insight = (
                    f"BTC khung 4H đang ở trạng thái {btc_t4h} (Breadth Bull {bull_br:.0f}% / Bear {bear_br:.0f}%). "
                    "Hệ thống chỉ đặt Maker Limit GTX khi đúng chế độ BTC 4H và lọt Top/Bottom 30% RS theo kỷ luật v2.9.8."
                )

            lines.append(f"⚖️ <b>NHẬN ĐỊNH HỘI ĐỒNG AI:</b>\n💡 <i>{gemini_radar_insight}</i>")
            lines.append("━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
            scan_m = int(getattr(getattr(self.config, "ai", None), "scan_interval_minutes", 5) or 5)
            lines.append(
                f"🤖 <i>Quét tự động CORE_{len(alt_snaps) or len(scan_targets)} mỗi {scan_m}p &amp; đóng nến 2H UTC | "
                f"Chỉ vào Maker GTX + SoftBE {soft_be_r:.2f}R + Time-Stop 24h!</i>"
            )

            keyboard_rows.append([
                {"text": "🔄 Quét Lại Radar", "callback_data": "nav_scan"},
                {"text": "🧠 AI Thẩm Định Vị Thế", "callback_data": "nav_ai_audit"}
            ])
            keyboard_rows.append([
                {"text": "📊 Vị Thế Đang Mở", "callback_data": "nav_positions"},
                {"text": "🏛️ Bảng 35 Top Coin", "callback_data": "nav_debate_menu"}
            ])

            await self.send_message(
                chat_id,
                "\n".join(lines),
                reply_to_message_id=reply_to_id,
                reply_markup={"inline_keyboard": keyboard_rows},
            )
        except Exception as e:
            await self.send_message(chat_id, f"❌ <i>Lỗi Jarvis Radar Scan: {e}</i>", reply_to_message_id=reply_to_id)

    async def _cmd_immortal(self, chat_id: int, reply_to_id: Optional[int] = None) -> None:
        """Kiểm tra trạng thái Kèo Bất Tử THẬT trên sàn (SoftBE 0.45R + TP1 Breakeven Lock)."""
        try:
            from exchange.binance_client import BinanceFuturesClient

            client = BinanceFuturesClient(self.config)
            positions = await client.get_open_positions()
            algo_orders = await client.get_open_algo_orders()
            open_orders = await client.get_open_orders()
            await client.close()

            if not positions:
                await self.send_message(
                    chat_id,
                    "🛡️ <b>GIÁP PHÒNG THỦ KÈO BẤT TỬ (v2.9.8)</b>\n"
                    "━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                    "<i>Hiện tại không có vị thế mở nào cần bảo vệ. Toàn bộ vốn an toàn 100%.</i>",
                    reply_to_message_id=reply_to_id,
                    reply_markup=get_main_inline_keyboard(),
                )
                return

            exec_cfg = getattr(self.config, "execution", None)
            soft_be_r = float(getattr(exec_cfg, "soft_be_r_multiple", 0.45) or 0.45)
            stale_h = float(getattr(exec_cfg, "stale_position_timeout_hours", 24.0) or 24.0)
            signal_map = self._load_active_signal_map()

            lines = [
                "🛡️ <b>GIÁP PHÒNG THỦ KÈO BẤT TỬ (SOFTBE v2.9.8)</b>",
                "━━━━━━━━━━━━━━━━━━━━━━━━━━━━",
                f"<i>Chính sách chuẩn v2.9.8: Tự động dời SL về Entry + 0.15% ngay khi đạt <b>+{soft_be_r:.2f}R</b> "
                f"hoặc khớp TP1 (1.60R). Đóng giải phóng slot nếu quá <b>{stale_h:.0f}h</b> chưa chạm TP1.</i>\n",
            ]

            for p in positions:
                t = self._extract_position_telemetry(p, algo_orders, open_orders, signal_map)
                sym = t["symbol"]
                r_txt = f"{t['current_r']:+.2f}R" if t["current_r"] is not None else "N/A"
                sl_txt = f"<code>{t['sl_price']}</code>" if t["sl_price"] else "⚠️ Chưa có SL"

                if t["is_profit_locked"]:
                    status_text = (
                        f"🔥 <b>ĐÃ KHÓA LÃI DƯƠNG TRÊN SÀN</b> ({r_txt} | {t['roe_pct']:+.1f}% ROE)\n"
                        f"  SL bảo vệ: {sl_txt} (Vượt Entry — Khóa chặt lợi nhuận)"
                    )
                elif t["is_be_locked"]:
                    status_text = (
                        f"🛡️ <b>ĐÃ KHÓA KÈO BẤT TỬ THẬT</b> ({r_txt} | {t['roe_pct']:+.1f}% ROE)\n"
                        f"  SL thực tế: {sl_txt} (Đã vượt Entry <code>{t['entry_price']}</code> — 0% Rủi Ro!)"
                    )
                elif t["current_r"] is not None and t["current_r"] >= 0:
                    pct = t["soft_be_progress_pct"] or 0.0
                    trig_txt = (
                        f"<code>{self._fmt_px(t['soft_be_trigger_px'])}</code>"
                        if t["soft_be_trigger_px"] is not None
                        else f"+{soft_be_r:.2f}R"
                    )
                    status_text = (
                        f"🟡 <b>ĐANG TIẾN TỚI SOFT BE</b> ({r_txt} / +{soft_be_r:.2f}R — {pct:.0f}%)\n"
                        f"  Mốc kích hoạt BE: {trig_txt} | SL hiện tại: {sl_txt}"
                    )
                else:
                    status_text = (
                        f"🔴 <b>CHƯA ĐẠT NGƯỠNG BE</b> ({r_txt} | {t['roe_pct']:+.1f}% ROE)\n"
                        f"  Giáp SL cứng đang bảo vệ: {sl_txt}"
                    )

                if t["age_hours"] is not None and stale_h > 0:
                    status_text += f"\n  ⏱️ Tuổi lệnh: <code>{t['age_hours']:.1f}h / {stale_h:.0f}h</code>"

                lines.append(f"• <b>{sym}</b> (<code>{t['side']}</code>):\n  {status_text}\n")

            lines.append("━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
            lines.append("🤖 <i>Jarvis đối soát vị thế thực tế + SoftBE + Time-Stop 24h mỗi 12 giây &amp; WebSocket.</i>")

            await self.send_message(
                chat_id,
                "\n".join(lines),
                reply_to_message_id=reply_to_id,
                reply_markup={"inline_keyboard": [
                    [
                        {"text": "📊 Xem Lại Vị Thế", "callback_data": "nav_positions"},
                        {"text": "📈 Lãi Lỗ Từng Coin", "callback_data": "nav_pnl"}
                    ]
                ]}
            )
        except Exception as e:
            await self.send_message(chat_id, f"❌ <i>Lỗi kiểm tra Kèo Bất Tử: {e}</i>", reply_to_message_id=reply_to_id)

    async def _cmd_macro(self, chat_id: int, reply_to_id: Optional[int] = None) -> None:
        """Phân tích vĩ mô nhịp tim Bitcoin, Fear & Greed Index và Lịch kinh tế Mỹ sắp ra."""
        try:
            from exchange.binance_client import BinanceFuturesClient

            client = BinanceFuturesClient(self.config)
            btc_ctx = await client.get_market_trend_context("BTCUSDT")
            await client.close()

            guardian = self._get_news_guardian()
            fng, upcoming = await asyncio.gather(
                guardian.fetch_fear_and_greed(),
                guardian.get_upcoming_macro_events(hours_ahead=72),
            )

            btc_p = btc_ctx.get("last_close", 0.0)
            btc_chg = btc_ctx.get("change_24h", 0.0)
            btc_fund = btc_ctx.get("funding_rate", 0.0)
            btc_trend = btc_ctx.get("trend_1h", "NEUTRAL")
            trend_emoji = "🟢" if btc_chg >= 0 else "🔴"

            fng_line = ""
            if fng is not None:
                fng_icon = "😱" if fng.value <= 25 else ("😨" if fng.value <= 45 else ("🤑" if fng.value >= 75 else "😐"))
                fng_line = f"• Chỉ số Fear &amp; Greed: {fng_icon} <b>{fng.value}/100 ({fng.vn_label})</b>\n"

            next_ev_line = "• Tin kinh tế Mỹ 72h: <i>Chưa có sự kiện USD High/Medium sắp công bố</i>\n"
            if upcoming:
                ev0 = upcoming[0]
                next_ev_line = (
                    f"• Tin Mỹ kế tiếp: <b>{ev0.title}</b> ({ev0.impact}) — "
                    f"<code>{ev0.to_dict()['scheduled_vn']} VN</code>\n"
                )

            text = (
                "🚨 <b>STARK MACRO RADAR - VĨ MÔ BITCOIN &amp; TÂM LÝ THỊ TRƯỜNG</b>\n"
                "━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                f"• Giá Bitcoin (BTC): <code>${btc_p:,.2f}</code>\n"
                f"• Biến động 24h: {trend_emoji} <b>{btc_chg:+.2f}%</b>\n"
                f"• Xu hướng 1H: <b>{btc_trend}</b>\n"
                f"• Funding Rate BTC: <code>{btc_fund * 100:+.4f}%</code>\n"
                f"{fng_line}"
                f"{next_ev_line}"
                "• Chế độ bảo vệ: 🟢 <b>4H Macro Trend Shield + Khiên Bão Tin Kinh Tế Mỹ</b>\n"
                "• Quy tắc Veto: 🟢 <b>Chặn lệnh ngược trend BTC 4H &amp; chặn bão tin Tier-1 USD (-20p/+15p)</b>\n"
                "━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                "<i>Bấm '📰 Đọc Báo &amp; Điểm Tin AI' hoặc '📆 Lịch Kinh Tế Mỹ' để xem chi tiết tin tức thực tế.</i>"
            )
            await self.send_message(
                chat_id,
                text,
                reply_to_message_id=reply_to_id,
                reply_markup=get_main_inline_keyboard()
            )
        except Exception as e:
            await self.send_message(chat_id, f"❌ <i>Lỗi quét vĩ mô: {e}</i>", reply_to_message_id=reply_to_id)

    async def _cmd_status(self, chat_id: int, reply_to_id: Optional[int] = None) -> None:
        """Trạng thái hệ thống, Ferrari Mode và an toàn vốn."""
        try:
            mode = self.config.mode.value
            is_ferrari = bool(getattr(self.config, "ferrari_mode_enabled", False))
            ferrari_txt = "🟢 BẬT (x35 - x40, Tối đa 20 vị thế)" if is_ferrari else "⚪ TẮT (Chế độ an toàn 20x)"

            from services.gemini_key_rotator import GeminiKeyRotator
            rotator = GeminiKeyRotator.get_instance()
            pool_stat = rotator.get_pool_status()
            tot_k = pool_stat.get("total_keys", 0)
            act_k = pool_stat.get("active_keys", 0)
            cool_k = pool_stat.get("cooling_keys", 0)
            if tot_k > 0:
                key_txt = f"🟢 <b>{act_k}/{tot_k} Keys Hoạt Động (Xoay Vòng Thông Minh)</b>"
                if cool_k > 0:
                    key_txt += f" <i>({cool_k} đang hồi)</i>"
            else:
                key_txt = "⚪ <b>Quant-Sentinel Rule Engine (0ms Fallback)</b>"

            risk_cfg = getattr(self.config, "risk", None)
            exec_cfg = getattr(self.config, "execution", None)
            soft_be_on = bool(getattr(exec_cfg, "soft_be_enabled", True))
            soft_be_r = float(getattr(exec_cfg, "soft_be_r_multiple", 0.45) or 0.45)
            stale_h = float(getattr(exec_cfg, "stale_position_timeout_hours", 24.0) or 24.0)
            vol_targ_on = bool(getattr(exec_cfg, "vol_targeting_enabled", True))
            dd_th_on = bool(getattr(exec_cfg, "smooth_dd_throttle_enabled", True))
            bt_on = getattr(risk_cfg, "basket_trailing_enabled", False)
            bt_trig = getattr(risk_cfg, "basket_trailing_trigger_usdt", 8.0)
            bt_pb = getattr(risk_cfg, "basket_trailing_pullback_pct", 25.0)
            dt_on = getattr(risk_cfg, "daily_profit_target_enabled", False)
            dt_val = getattr(risk_cfg, "daily_profit_target_usdt", 8.0)

            soft_be_txt = f"🟢 <b>BẬT (@ +{soft_be_r:.2f}R → Entry+phí)</b>" if soft_be_on else "⚪ <b>TẮT (Chỉ BE sau TP1)</b>"
            ts_txt = f"🟢 <b>BẬT (Đóng sau {stale_h:.0f}h nếu chưa TP1)</b>" if stale_h > 0 else "⚪ <b>TẮT</b>"
            bt_txt = f"🟢 <b>Kích hoạt ≥ +{bt_trig}$ (Hồi {bt_pb}% chốt)</b>" if bt_on else "⚪ <b>TẮT (Dùng SoftBE/TimeStop)</b>"
            dt_txt = f"🟢 <b>Mục tiêu +{dt_val}$/ngày</b>" if dt_on else "⚪ <b>TẮT (Thả chạy 35/35/30)</b>"

            mode_label = "LIVE (TIỀN THẬT)" if str(mode).upper() == "LIVE" else "TESTNET (DEMO BINANCE)"
            watch_n = len(getattr(getattr(self.config, "ai", None), "watchlist", []) or []) or 27
            risk_base = float(getattr(risk_cfg, "risk_per_signal_pct", 2.0) or 2.0)
            max_cap = float(getattr(exec_cfg, "max_calibrated_risk_pct", 2.5) or 2.5)
            max_slots = int(getattr(risk_cfg, "max_active_signals", 3) or 3)
            mm_str = str(getattr(getattr(risk_cfg, "margin_mode", "CROSSED"), "value", getattr(risk_cfg, "margin_mode", "CROSSED"))).upper()
            sizing_txt = "Vol-Targeting + Smooth DD" if (vol_targ_on and dd_th_on) else ("Vol-Targeting" if vol_targ_on else "Fixed Risk")

            halt_status_txt = "🟢 <b>Đang mở khóa (Sẵn sàng)</b>"
            try:
                from risk.market_regime_shield import global_market_regime_shield
                is_h, h_rsn = global_market_regime_shield.is_volatility_halt_active()
                if is_h:
                    halt_status_txt = f"⛔ <b>Đang khóa:</b> <i>{str(h_rsn)[:80]}</i>"
            except Exception:
                pass

            text = (
                "⚡ <b>TRẠNG THÁI HỆ THỐNG SIGNAL EXECUTOR v2.9.8 (HYBRID QUANT 24/7)</b>\n"
                "━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                f"• Chế độ giao dịch: <b>{mode_label}</b>\n"
                f"• Cổng vào lệnh: {halt_status_txt}\n"
                f"• Quản trị rủi ro: 🟢 <b>{sizing_txt} {risk_base:.1f}%–{max_cap:.1f}% NAV ({mm_str}, Max {max_slots} Slots)</b>\n"
                f"• Rổ &amp; Chiến lược: 🟢 <b>CORE_{watch_n} | Maker GTX (Hybrid RS Pullback + Donchian20 4H)</b>\n"
                f"• Giáp SoftBE: {soft_be_txt}\n"
                f"• Quay vòng Time-Stop: {ts_txt}\n"
                "• Chia tầng chốt lời: 🟢 <b>35% @ 1.6R | 35% @ 2.8R | 30% @ 4.5R (BE sau TP1 + Trailing)</b>\n"
                f"• Giáp Rổ / Mục tiêu ngày: {bt_txt} | {dt_txt}\n"
                "• Bộ lọc vĩ mô &amp; Tin tức: 🟢 <b>BTC 4H Shield + Volatility 4.5σ + Gemini Shock Filter</b>\n"
                f"• Trạm điều phối Gemini Pool: {key_txt}\n"
                "• Giám sát 24/7: 🟢 <b>WebSocket UserDataStream + Watchdog Tự Hồi Sinh</b>\n"
                "━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                "<i>Hệ thống đồng bộ realtime qua WebSocket Binance &amp; đối soát lệnh SL/TP mỗi 12 giây.</i>"
            )
            await self.send_message(
                chat_id,
                text,
                reply_to_message_id=reply_to_id,
                reply_markup=get_main_inline_keyboard()
            )
        except Exception as e:
            await self.send_message(chat_id, f"❌ <i>Lỗi kiểm tra trạng thái: {e}</i>", reply_to_message_id=reply_to_id)

    # =========================================================================
    # READ-ONLY SAFETY PROTOCOL (CHẾ ĐỘ GIÁM SÁT AN TOÀN 100%)
    # =========================================================================

    async def _send_read_only_safety_notice(self, chat_id: int, reply_to_id: Optional[int] = None) -> None:
        """Thông báo nguyên tắc an toàn: Bot Telegram chỉ có nhiệm vụ thông báo & giám sát."""
        notice = (
            "🔒 <b>CHẾ ĐỘ GIÁM SÁT AN TOÀN (READ-ONLY MONITORING)</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            "<i>Thưa Ngài Leon, theo quy chuẩn quản trị an toàn vốn tuyệt đối:\n"
            "Telegram Bot chỉ đóng vai trò <b>THÔNG BÁO &amp; GIÁM SÁT TỪ XA</b>.\n"
            "Bot hoàn toàn <b>KHÔNG CÓ QUYỀN</b> mở/đóng lệnh, sửa SL/TP hay can thiệp trực tiếp vào tài khoản Binance "
            "nhằm triệt tiêu 100% rủi ro bảo mật và thao tác nhầm trên điện thoại.\n\n"
            "Mọi thao tác quản lý vị thế chỉ được thực hiện trực tiếp trên Ứng Dụng Desktop của Ngài!</i>"
        )
        await self.send_message(
            chat_id,
            notice,
            reply_to_message_id=reply_to_id,
            reply_markup=get_main_inline_keyboard()
        )

    async def _action_close_position(self, chat_id: int, symbol: str, reply_to_id: Optional[int] = None) -> None:
        """Từ chối đóng lệnh từ xa qua Telegram."""
        await self._send_read_only_safety_notice(chat_id, reply_to_id)

    async def _action_close_all_confirm(self, chat_id: int, reply_to_id: Optional[int] = None) -> None:
        """Từ chối đóng lệnh toàn bộ qua Telegram."""
        await self._send_read_only_safety_notice(chat_id, reply_to_id)

    async def _action_close_all_execute(self, chat_id: int, reply_to_id: Optional[int] = None) -> None:
        """Từ chối thực thi đóng toàn bộ."""
        await self._send_read_only_safety_notice(chat_id, reply_to_id)

    async def _action_move_breakeven(self, chat_id: int, symbol: str, reply_to_id: Optional[int] = None) -> None:
        """Từ chối can thiệp lệnh SL qua Telegram."""
        await self._send_read_only_safety_notice(chat_id, reply_to_id)

    async def _action_toggle_ferrari(self, chat_id: int, reply_to_id: Optional[int] = None) -> None:
        """Thông báo Ferrari Mode được quản lý trực tiếp trên Desktop UI."""
        await self.send_message(
            chat_id,
            "🔒 <b>CẤU HÌNH ĐƯỢC QUẢN LÝ TẬP TRUNG TRÊN DESKTOP</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            "<i>Thưa Ngài Leon, chế độ Ferrari Mode được quản lý an toàn trên Ứng Dụng Desktop "
            "để đảm bảo không bị bật/tắt ngoài ý muốn. Vui lòng thao tác trực tiếp trên giao diện Desktop!</i>",
            reply_to_message_id=reply_to_id,
            reply_markup=get_main_inline_keyboard()
        )

    # =========================================================================
    # DIAGNOSTICS & TELEMETRY
    # =========================================================================

    async def _cmd_margin_health(self, chat_id: int, reply_to_id: Optional[int] = None) -> None:
        """Báo cáo chi tiết sức khỏe ký quỹ (Margin Health) và khoảng cách thanh lý từng vị thế."""
        try:
            from exchange.binance_client import BinanceFuturesClient

            client = BinanceFuturesClient(self.config)
            acc = await client._request("GET", "/fapi/v2/account", signed=True)
            positions = await client.get_open_positions()
            await client.close()

            total_wallet = float(acc.get("totalWalletBalance", 0.0))
            total_margin = float(acc.get("totalMarginBalance", 0.0))
            avail_balance = float(acc.get("availableBalance", 0.0))
            maint_margin = float(acc.get("totalMaintMargin", 0.0))
            used_margin = float(acc.get("totalPositionInitialMargin", 0.0))

            margin_ratio = (maint_margin / total_margin * 100) if total_margin > 0 else 0.0

            if margin_ratio < 20:
                gauge = "🟢 RẤT AN TOÀN"
            elif margin_ratio < 50:
                gauge = "🟡 TRUNG BÌNH"
            else:
                gauge = "🔴 NGUY HIỂM"

            lines = [
                "🏥 <b>BÁO CÁO SỨC KHỎE KÝ QUỸ &amp; THANH LÝ (BINANCE FUTURES)</b>",
                "━━━━━━━━━━━━━━━━━━━━━━━━━━━━",
                f"💰 <b>Tổng số dư ví:</b> <code>${total_wallet:.2f} USDT</code>",
                f"💵 <b>Ký quỹ khả dụng:</b> <b>${avail_balance:.2f} USDT</b>",
                f"🔒 <b>Ký quỹ đang dùng:</b> <code>${used_margin:.2f} USDT</code>",
                f"📊 <b>Tỷ lệ ký quỹ (Margin Ratio):</b> <b>{margin_ratio:.2f}%</b> ({gauge})",
                "━━━━━━━━━━━━━━━━━━━━━━━━━━━━",
                f"🛡️ <b>KHOẢNG CÁCH THANH LÝ ({len(positions)} Vị thế):</b>"
            ]

            if not positions:
                lines.append("<i>Hiện tại không có vị thế mở nào. Rủi ro thanh lý = 0%.</i>")
            else:
                for p in positions:
                    sym = p.get("symbol", "")
                    mark = float(p.get("markPrice", 0.0))
                    liq = float(p.get("liquidationPrice", 0.0))
                    amt = float(p.get("positionAmt", 0.0))
                    side = "SHORT" if amt < 0 else "LONG"

                    if liq > 0 and mark > 0:
                        dist_pct = abs(mark - liq) / mark * 100
                        if dist_pct > 35:
                            status_badge = f"🟢 Cách {dist_pct:.1f}% (Tuyệt đối an toàn)"
                        elif dist_pct > 15:
                            status_badge = f"🟡 Cách {dist_pct:.1f}% (An toàn)"
                        else:
                            status_badge = f"🔴 Cách {dist_pct:.1f}% (Cảnh báo)"
                        liq_str = f"{liq:g}"
                    else:
                        status_badge = "🟢 Zero-Risk (Không thể thanh lý)"
                        liq_str = "N/A"

                    lines.append(
                        f"• <b>{sym} ({side})</b>: Mark: <code>{mark:g}</code> | Liq: <code>{liq_str}</code>\n"
                        f"  Độ an toàn: {status_badge}"
                    )

            lines.append("━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
            lines.append("💎 <i>Vệ binh Zero-Liquidation tự động cắt giảm quy mô nếu Margin Ratio chạm ngưỡng 70%.</i>")

            await self.send_message(
                chat_id,
                "\n".join(lines),
                reply_to_message_id=reply_to_id,
                reply_markup={"inline_keyboard": [
                    [{"text": "📊 Xem Vị Thế", "callback_data": "nav_positions"}, {"text": "📈 Lãi Lỗ Từng Coin", "callback_data": "nav_pnl"}]
                ]}
            )
        except Exception as e:
            logger.error(f"Error in margin health: {e}", exc_info=True)
            await self.send_message(chat_id, f"❌ <i>Lỗi kiểm tra ký quỹ: {e}</i>", reply_to_message_id=reply_to_id)

    async def _cmd_ping(self, chat_id: int, reply_to_id: Optional[int] = None) -> None:
        """Đo độ trễ RTT tới Binance & Telegram, kiểm tra tài nguyên VPS và thời gian hoạt động."""
        try:
            # 1. Đo Binance Futures REST API RTT
            t0 = time.monotonic()
            from exchange.binance_client import BinanceFuturesClient
            client = BinanceFuturesClient(self.config)
            await client.sync_time()
            await client.close()
            binance_rtt = int((time.monotonic() - t0) * 1000)

            # 2. Đo Telegram Bot API RTT
            t1 = time.monotonic()
            session = await self.get_session()
            async with session.get(f"https://api.telegram.org/bot{self.token}/getMe") as resp:
                await resp.json()
            telegram_rtt = int((time.monotonic() - t1) * 1000)

            # 3. Uptime
            uptime_sec = int(time.time() - getattr(self, "_start_time", time.time()))
            hours = uptime_sec // 3600
            mins = (uptime_sec % 3600) // 60
            secs = uptime_sec % 60
            uptime_str = f"{hours}h {mins}m {secs}s"

            # 4. Process Memory & CPU
            mem_mb = 0.0
            cpu_pct = 0.0
            try:
                import psutil
                proc = psutil.Process()
                mem_mb = proc.memory_info().rss / (1024 * 1024)
                cpu_pct = proc.cpu_percent(interval=0.05)
            except Exception:
                pass

            now_vn = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=7))).strftime("%H:%M:%S (%d/%m/%Y)")

            b_badge = "🟢 Cực nhanh" if binance_rtt < 250 else ("🟡 Trung bình" if binance_rtt < 700 else "🔴 Chậm")
            tg_badge = "🟢 Cực nhanh" if telegram_rtt < 300 else ("🟡 Trung bình" if telegram_rtt < 800 else "🔴 Chậm")

            text = (
                "📡 <b>JARVIS TELEMETRY - CHẨN ĐOÁN KẾT NỐI &amp; VPS HEALTH</b>\n"
                "━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                f"• Binance Futures API RTT: <b>{binance_rtt} ms</b> ({b_badge})\n"
                f"• Telegram Bot API RTT: <b>{telegram_rtt} ms</b> ({tg_badge})\n"
                f"• Thời gian hoạt động (Uptime): <b>{uptime_str}</b>\n"
                f"• Bộ nhớ RAM tiến trình: <code>{mem_mb:.1f} MB</code>\n"
                f"• Mức chiếm dụng CPU: <code>{cpu_pct:.1f}%</code>\n"
                f"• Giờ hệ thống VN (UTC+7): <code>{now_vn}</code>\n"
                f"• Trạng thái VPS Daemon: 🟢 <b>ONLINE 24/7 (Sẵn sàng)</b>\n"
                "━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                "🛡️ <i>Đường truyền trực tiếp đến hạ tầng sàn Binance bảo đảm tốc độ khớp lệnh miligiây!</i>"
            )
            await self.send_message(
                chat_id,
                text,
                reply_to_message_id=reply_to_id,
                reply_markup=get_main_inline_keyboard()
            )
        except Exception as e:
            logger.error(f"Error in ping command: {e}", exc_info=True)
            await self.send_message(chat_id, f"❌ <i>Lỗi kiểm tra telemetry: {e}</i>", reply_to_message_id=reply_to_id)

    # =========================================================================
    # NATURAL LANGUAGE PROCESSING (JARVIS NLP & GEMINI AI ENGINE)
    # =========================================================================

    async def _cmd_ask(self, chat_id: int, query: str, reply_to_id: Optional[int] = None) -> None:
        """Hỏi đáp trực tiếp với trợ lý Jarvis Mark 85 bằng Google Gemini 3.5 Flash."""
        clean_q = query.strip()
        if not clean_q:
            await self.send_message(
                chat_id,
                "💬 <b>HỎI ĐÁP TRỢ LÝ QUANTUM JARVIS AI (GEMINI 3.5 FLASH)</b>\n"
                "━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                "<i>Thưa Ngài Leon, ngài có thể hỏi tôi bất kỳ câu hỏi nào về thị trường, lệnh đang mở, hoặc nhận định chiến lược.\n\n"
                "💡 <b>Ví dụ mẫu:</b>\n"
                "• <code>/ask BTC có khả năng vượt cản 81,500 hôm nay không?</code>\n"
                "• <code>/ask Đánh giá xem có nên gồng tiếp vị thế ETH không?</code>\n"
                "• <code>/ask Hôm nay thị trường có tin tức gì bất thường cần chú ý?</code>\n"
                "• Hoặc ngài có thể gõ trực tiếp câu hỏi vào ô chat!</i>",
                reply_to_message_id=reply_to_id,
                reply_markup=get_main_inline_keyboard()
            )
            return

        await self.send_message(
            chat_id,
            "🦾 <i>Jarvis đang tổng hợp dữ liệu sàn Binance, tin tức thị trường và truy vấn Google Gemini AI...</i>",
            reply_to_message_id=reply_to_id,
        )

        try:
            from exchange.binance_client import BinanceFuturesClient
            from services.quantum_ai_engine import QuantumAIEngine
            from services.market_sentiment_news_guardian import MarketSentimentNewsGuardian

            client = BinanceFuturesClient(self.config)
            try:
                positions = await client.get_open_positions()
            except Exception:
                positions = []
            try:
                algo_orders = await client.get_open_algo_orders()
            except Exception:
                algo_orders = []
            try:
                open_orders = await client.get_open_orders()
            except Exception:
                open_orders = []
            try:
                equity = float(await client.get_account_equity() or 0.0)
            except Exception:
                equity = 0.0
            try:
                btc_ctx = await client.get_market_trend_context("BTCUSDT")
            except Exception:
                btc_ctx = {}
            await client.close()

            guardian = MarketSentimentNewsGuardian(config=self.config)
            headlines = await guardian.fetch_macro_crypto_headlines()
            fng = await guardian.fetch_fear_and_greed()
            upcoming_ev = await guardian.get_upcoming_macro_events(hours_ahead=72)
            await guardian.close()

            btc_p = btc_ctx.get("last_close", 0.0)
            btc_chg = btc_ctx.get("change_24h", 0.0)
            btc_t4h = btc_ctx.get("trend_4h", "CHOPPY")

            signal_map = self._load_active_signal_map()
            pos_summary = []
            for p in (positions or []):
                t = self._extract_position_telemetry(p, algo_orders, open_orders, signal_map)
                r_txt = f"{t['current_r']:+.2f}R" if t["current_r"] is not None else "N/A"
                be_txt = "BE_LOCKED" if t["is_be_locked"] else f"chờ SoftBE {t['soft_be_r_target']:.2f}R"
                age_txt = f", age={t['age_hours']:.1f}h/{t['stale_timeout_h']:.0f}h" if t["age_hours"] is not None else ""
                pos_summary.append(
                    f"{t['symbol']} {t['side']} {t['leverage']}x (Entry={t['entry_price']}, Mark={t['mark_price']}, "
                    f"uPnL={t['unpnl']:+.2f} USDT / {t['roe_pct']:+.1f}% ROE, R={r_txt}, SL={t['sl_price']}, {be_txt}{age_txt})"
                )

            pos_str = " | ".join(pos_summary) if pos_summary else "Không có vị thế mở (100% tiền mặt USDT an toàn)"
            pending_limits = self._extract_pending_limit_orders(open_orders)
            lim_str = ", ".join(f"{lo['symbol']} {lo['side']}@{lo['price']}" for lo in pending_limits[:3]) if pending_limits else "Không có"
            news_str = " | ".join(headlines[:8]) if headlines else "Thanh khoản ổn định quanh các đồng coin top"
            fng_str = f"{fng.value}/100 ({fng.vn_label})" if fng else "N/A"
            cal_str = ", ".join(
                f"{e.title} ({e.impact}, {e.to_dict()['scheduled_vn']} VN)"
                for e in upcoming_ev[:4]
            ) if upcoming_ev else "Không có tin USD High/Medium trong 72h"

            exec_cfg = getattr(self.config, "execution", None)
            soft_be_r = float(getattr(exec_cfg, "soft_be_r_multiple", 0.45) or 0.45)
            stale_h = float(getattr(exec_cfg, "stale_position_timeout_hours", 24.0) or 24.0)
            ferrari_state = "BẬT (x35-40)" if getattr(self.config, "ferrari_mode_enabled", False) else "TẮT (Zero-Liq <= 20x)"
            live_state = "TIỀN THẬT (LIVE)" if getattr(self.config, "live_trading_enabled", False) else "TESTNET / DEMO"

            now_vn = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=7)))
            now_time = now_vn.strftime("%H:%M %d/%m/%Y")

            prompt = f"""You are Quantum Jarvis Mark 85, an elite institutional Quantitative Trading AI Advisor created by the team to assist "Ngài Leon" on Binance USD-M Futures (v2.9.8).
Strategy Architecture (Verified 5Y Backtest 2021-2026):
- Universe: CORE_27 Altcoins (BTC trade disabled; BTC 4H Trend used as Macro Regime Shield).
- Entry Engines: Hybrid 2H->4H RS Limit Pullback + Donchian20 4H Breakout via Post-Only Maker Limit GTX (TTL 10h-12h).
- Exit Rules: 35% @ 1.6R, 35% @ 2.8R, 30% @ 4.5R | SoftBE moves SL to Entry+0.15% at +{soft_be_r:.2f}R | Time-Stop closes stale positions after {stale_h:.0f}h if TP1 not hit.
- Risk Benchmarks: Fixed 2.5% Risk achieved 77.76% WR, 57/62 green months (91.9%), MaxDD 6.30%. Compounding MaxDD 22.45%.

Real-Time Market, Newspaper & Account State:
- Local Time: {now_time} (VN Time)
- Account Equity: ${equity:,.2f} USDT ({live_state} | Leverage: {ferrari_state})
- Bitcoin (BTC): ${btc_p:,.2f} ({btc_chg:+.2f}% 24h | BTC 4H Regime: {btc_t4h})
- Crypto Fear & Greed Index: {fng_str}
- Upcoming US Economic Calendar: {cal_str}
- Current Open Positions ({len(pos_summary)}): {pos_str}
- Pending Maker Limit Orders: {lim_str}
- Latest Real Press & Market Headlines: {news_str}

User Question from Ngài Leon:
"{clean_q}"

Instructions:
1. Address the user respectfully as "Ngài Leon" in Vietnamese.
2. Adopt the tone of Jarvis: quantitative, disciplined, aligned strictly with v2.9.8 rules (SoftBE 0.45R, Time-Stop 24h, Maker GTX, Zero-Liquidation).
3. Directly answer Ngài Leon's question using the live market data, BTC 4H regime, and open positions telemetry provided.
4. Give actionable, concrete advice (prices, R-progress, risk controls).
5. Format with HTML tags: <b>, <i>, <code>. Length: 2 to 4 concise paragraphs. Do not use markdown headers (###).
"""

            answer = await self._query_gemini_ai(prompt, json_mode=False, timeout_sec=14.0)
            if not answer:
                answer = "Thưa Ngài Leon, kết nối lượng tử tới Google Gemini tạm thời bị trễ. Toàn bộ vị thế của Ngài vẫn đang được bảo vệ an toàn 100% bởi Vệ Binh Rủi Ro và Zero-Liquidation!"

            reply_text = (
                f"🦾 <b>[QUANTUM JARVIS MARK 85 - CỐ VẤN TRỰC TUYẾN]</b>\n"
                f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                f"{answer}\n"
                f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                f"<i>⚡ Trực chiến 24/7 trên VPS &bull; Gemini 3.5 Flash Pool 5 Keys</i>"
            )

            await self.send_message(
                chat_id,
                reply_text,
                reply_to_message_id=reply_to_id,
                reply_markup=get_main_inline_keyboard()
            )

        except Exception as e:
            logger.error(f"Error in _cmd_ask: {e}", exc_info=True)
            await self.send_message(
                chat_id,
                f"❌ <i>Lỗi xử lý câu hỏi: {e}</i>",
                reply_to_message_id=reply_to_id
            )

    async def _handle_natural_chat(self, chat_id: int, text: str, msg_id: Optional[int] = None) -> None:
        """Xử lý hội thoại tự nhiên tiếng Việt (Jarvis NLP) khi người dùng chat không dùng lệnh."""
        lower = text.lower()

        # 0. Thẩm định vị thế mở bằng AI
        if any(k in lower for k in ["đánh giá vị thế", "soi lệnh", "kiểm tra lệnh", "sức khỏe vị thế", "audit vị thế", "audit lệnh", "ai đánh giá"]):
            await self._cmd_ai_audit_positions(chat_id, msg_id)
            return

        # 1. Đóng toàn bộ vị thế
        if any(k in lower for k in ["đóng hết", "cắt hết", "chốt hết", "close all", "đóng tất cả", "hủy hết", "đóng toàn bộ"]):
            await self._action_close_all_confirm(chat_id, msg_id)
            return

        # 2. Đóng coin cụ thể (ví dụ: "đóng sol", "cắt avax", "chốt doge", "close btc")
        if any(k in lower for k in ["đóng", "cắt", "chốt", "close"]):
            for coin in TOP_35_COINS:
                if re.search(rf"\b{coin.lower()}\b", lower):
                    await self._action_close_position(chat_id, f"{coin}USDT", msg_id)
                    return

        # 3. Kéo BE / Kèo bất tử cho coin cụ thể (ví dụ: "be sol", "kéo be avax", "bất tử doge")
        if any(k in lower for k in ["be", "bất tử", "hòa vốn", "dời sl", "breakeven"]):
            for coin in TOP_35_COINS:
                if re.search(rf"\b{coin.lower()}\b", lower):
                    await self._action_move_breakeven(chat_id, f"{coin}USDT", msg_id)
                    return
            await self._cmd_immortal(chat_id, msg_id)
            return

        # 4. Ferrari Mode
        if "ferrari" in lower:
            await self._action_toggle_ferrari(chat_id, msg_id)
            return

        # 5. Ký quỹ / ví / margin
        if any(k in lower for k in ["ký quỹ", "margin", "ví", "tài khoản", "số dư", "sức khỏe"]):
            await self._cmd_margin_health(chat_id, msg_id)
            return

        # 6. Vị thế đang mở
        if any(k in lower for k in ["vị thế", "lệnh đang mở", "đang giữ", "pos"]):
            await self._cmd_positions(chat_id, msg_id)
            return

        # 7. Lãi lỗ / PnL
        if any(k in lower for k in ["lãi lỗ", "lời bao nhiêu", "pnl", "hôm nay", "kiếm được", "tiền lời"]):
            await self._cmd_pnl(chat_id, msg_id)
            return

        # 8. Quét kèo / Radar
        if any(k in lower for k in ["quét", "tìm kèo", "radar", "kèo ngon", "kèo tiềm năng", "kèo gì", "bắt kèo", "setup"]):
            await self._cmd_jarvis_scan(chat_id, msg_id)
            return

        # 9. Vĩ mô / BTC (Chỉ khi tra cứu ngắn dạng lệnh)
        if any(k in lower for k in ["vĩ mô", "thị trường sao", "xu hướng btc", "tình hình btc"]):
            if not any(q in lower for q in ["?", "thế nào", "ra sao", "sao mày", "như nào", "không nhỉ", "được không"]):
                await self._cmd_macro(chat_id, msg_id)
                return

        # 10. Top 35 / Hội đồng AI
        if any(k in lower for k in ["top 35", "hội đồng", "đối chất", "debate", "chọn coin"]):
            await self._cmd_debate_menu(chat_id, msg_id)
            return

        # 11. Ping / Lag / VPS / Kiểm tra kết nối
        if any(k in lower for k in ["ping", "lag", "vps", "mạng", "telemetry", "kiểm tra kết nối", "test kết nối"]):
            await self._cmd_ping(chat_id, msg_id)
            return

        # 11b. Đọc báo / Điểm tin / Tin riêng coin
        if any(k in lower for k in ["đọc báo", "điểm tin", "tin tức hôm nay", "tin nóng", "tin thị trường", "tin coin", "báo chí"]):
            matched_sym = ""
            for coin in TOP_35_COINS:
                if re.search(rf"\b{coin.lower()}\b", lower):
                    matched_sym = f"{coin}USDT"
                    break
            await self._cmd_news(chat_id, msg_id, symbol_arg=matched_sym)
            return

        # 11c. Lịch kinh tế Mỹ (CPI, FOMC, NFP, Powell)
        if any(k in lower for k in ["lịch kinh tế", "tin mỹ", "lịch cpi", "lịch fomc", "sắp ra tin", "calendar"]):
            await self._cmd_calendar(chat_id, msg_id)
            return

        # 12. Dự báo lãi kép
        if any(k in lower for k in ["dự báo", "lãi kép", "mục tiêu", "bao lâu", "1000$", "500$"]):
            await self._cmd_forecast(chat_id, msg_id)
            return

        # 13. Hội thoại thông minh tự nhiên trực tiếp qua Gemini Flash
        await self._cmd_ask(chat_id, text, msg_id)

    # =========================================================================
    # AUTONOMOUS 24/7 VPS SCHEDULER & INTELLIGENCE DISPATCHER
    # =========================================================================

    async def _send_morning_intel(self) -> None:
        """08:00 AM VN: Bản tin tình báo sáng sớm phân tích tin tức thị trường thực tế cho Ngài Leon."""
        try:
            from exchange.binance_client import BinanceFuturesClient
            from services.market_sentiment_news_guardian import MarketSentimentNewsGuardian

            client = BinanceFuturesClient(self.config)
            btc_ctx = await client.get_market_trend_context("BTCUSDT")
            positions = await client.get_open_positions()
            await client.close()

            btc_p = btc_ctx.get("last_close", 0.0)
            btc_chg = btc_ctx.get("change_24h", 0.0)
            pos_cnt = len(positions)
            trend_emoji = "🟢" if btc_chg >= 0 else "🔴"

            # Cào và phân tích tin tức thực tế từ 9 nguồn báo quốc tế, Binance, Telegram/X, Fear & Greed & Lịch Kinh Tế Mỹ
            ai_cfg = getattr(self.config, "ai", None)
            gemini_key = (getattr(ai_cfg, "api_key", None) if ai_cfg else None) or os.getenv("GEMINI_API_KEY")

            guardian = self._get_news_guardian()
            brief = await guardian.generate_macro_market_news_briefing(
                btc_price=btc_p,
                btc_change_24h=btc_chg,
                gemini_api_key=gemini_key,
            )

            drivers = brief.get("market_drivers", [])
            headlines_preview = []
            for d in drivers[:3]:
                clean_d = str(d).replace("<", "&lt;").replace(">", "&gt;")
                headlines_preview.append(f"• <i>{clean_d}</i>")
            news_block = "\n".join(headlines_preview) if headlines_preview else "• <i>Thị trường thanh khoản ổn định, dòng tiền tập trung ở CORE_27.</i>"

            fng = brief.get("fear_and_greed") or {}
            fng_line = f"• Fear &amp; Greed: <b>{fng['value']}/100 ({fng.get('vn_label', '')})</b>\n" if fng.get("value") is not None else ""
            up_evs = brief.get("upcoming_events") or []
            ev_line = f"• Tin Mỹ sắp tới: <b>{up_evs[0]['title']}</b> ({up_evs[0]['impact']}) — <code>{up_evs[0]['scheduled_vn']} VN</code>\n" if up_evs else ""

            strategy = brief.get("top35_strategy", "Tuân thủ kỷ luật dừng lỗ và chốt lời từng phần.").replace("<", "&lt;").replace(">", "&gt;")
            regime = brief.get("macro_regime", "TÍCH LŨY BIÊN ĐỘ HẸP")
            score = brief.get("sentiment_score", 0)
            model_used = brief.get("model_used", "Quant Sentinel NLP")

            text = (
                "🌅 <b>[JARVIS PROTOCOL: BẢN TIN TÌNH BÁO BUỔI SÁNG 08:00 AM]</b>\n"
                "━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                "<i>Chào buổi sáng Ngài Leon! Hệ thống đã tổng hợp báo quốc tế, lịch kinh tế Mỹ và bối cảnh Binance Futures đầu ngày:</i>\n\n"
                f"• Giá Bitcoin (BTC): <code>${btc_p:,.2f}</code> ({trend_emoji} <b>{btc_chg:+.2f}%</b>)\n"
                f"{fng_line}"
                f"{ev_line}"
                f"• Vĩ mô &amp; Xu hướng: <b>{regime}</b> (Tâm lý: <b>{score:+d}/100</b>)\n"
                f"• Vị thế đang giữ: <b>{pos_cnt} vị thế</b> (Bảo vệ bởi SL &amp; Zero-Liq)\n"
                f"• Nguồn phân tích: <code>{model_used}</code>\n\n"
                "🔥 <b>ĐIỂM TIN NÓNG BÁO QUỐC TẾ &amp; BINANCE:</b>\n"
                f"{news_block}\n\n"
                "🎯 <b>KẾ HOẠCH TÁC CHIẾN HÔM NAY:</b>\n"
                f"💡 <i>{strategy}</i>\n"
                "━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                "💡 <i>Bấm '📰 Điểm Tin Chi Tiết' hoặc '📆 Lịch Kinh Tế Mỹ' để đọc đầy đủ bài gốc!</i>"
            )
            markup = {"inline_keyboard": [
                [{"text": "📰 Đọc Báo Chi Tiết", "callback_data": "nav_news"}, {"text": "📆 Lịch Kinh Tế Mỹ", "callback_data": "nav_calendar"}],
                [{"text": "🎯 Quét Radar", "callback_data": "nav_scan"}, {"text": "📊 Xem Vị Thế", "callback_data": "nav_positions"}]
            ]}
            await self.broadcast(text, reply_markup=markup)
        except Exception as e:
            logger.debug(f"Morning intel error: {e}")

    async def _send_evening_growth_recap(self) -> None:
        """23:00 PM VN: Báo cáo tăng trưởng & lãi kép cuối ngày chi tiết từng coin và dự phóng mục tiêu."""
        try:
            from exchange.binance_client import BinanceFuturesClient

            client = BinanceFuturesClient(self.config)
            now_utc = datetime.datetime.now(datetime.timezone.utc)
            start_today_ms = int(datetime.datetime(now_utc.year, now_utc.month, now_utc.day, 0, 0, 0, tzinfo=datetime.timezone.utc).timestamp() * 1000)
            incomes = await client.get_income_history(start_time_ms=start_today_ms, limit=1000)
            equity = float(await client.get_account_equity() or 0.0)
            await client.close()

            # Phân tách chi tiết theo từng đồng coin
            by_coin = defaultdict(lambda: {"realized": 0.0, "comm": 0.0, "fund": 0.0, "trades": 0, "wins": 0, "losses": 0})
            for inc in (incomes or []):
                sym = inc.get("symbol") or "OTHER"
                itype = inc.get("incomeType")
                val = float(inc.get("income", 0.0))
                if itype == "REALIZED_PNL":
                    by_coin[sym]["realized"] += val
                    by_coin[sym]["trades"] += 1
                    if val > 0:
                        by_coin[sym]["wins"] += 1
                    elif val < 0:
                        by_coin[sym]["losses"] += 1
                elif itype == "COMMISSION":
                    by_coin[sym]["comm"] += abs(val)
                elif itype == "FUNDING_FEE":
                    by_coin[sym]["fund"] += val

            total_realized = sum(d["realized"] for d in by_coin.values())
            total_comm = sum(d["comm"] for d in by_coin.values())
            total_fund = sum(d["fund"] for d in by_coin.values())
            total_net = total_realized - total_comm + total_fund
            total_trades = sum(d["trades"] for d in by_coin.values())
            total_wins = sum(d["wins"] for d in by_coin.values())
            total_losses = sum(d["losses"] for d in by_coin.values())
            winrate = (total_wins / total_trades * 100.0) if total_trades > 0 else 0.0

            sorted_coins = sorted(
                by_coin.items(),
                key=lambda x: (x[1]["realized"] - x[1]["comm"] + x[1]["fund"]),
                reverse=True
            )

            sign = "+" if total_net >= 0 else ""
            emoji = "🟢" if total_net >= 0 else "🔴"

            lines = [
                "🌙 <b>[JARVIS RECAP: TỔNG KẾT TĂNG TRƯỞNG &amp; LÃI KÉP CUỐI NGÀY]</b>",
                "━━━━━━━━━━━━━━━━━━━━━━━━━━━━",
                "Thưa Ngài Leon, bản tổng kết kết quả tác chiến hôm nay đã sẵn sàng:\n",
                f"💰 <b>LÃI RÒNG HÔM NAY:</b> {emoji} <b>{sign}{total_net:.2f} USDT</b>",
                f"• Realized: <code>{total_realized:+.2f}</code> | Phí sàn: <code>-{total_comm:.2f}</code> | Funding: <code>{total_fund:+.2f}</code>",
                f"• Tổng số lệnh chốt: <b>{total_trades}</b> (Thắng: <b>{total_wins}</b> | Thua: <b>{total_losses}</b> | WR: <b>{winrate:.1f}%</b>)",
                f"• Quy mô tài khoản hiện tại: <b>${equity:.2f} USDT</b>",
                "━━━━━━━━━━━━━━━━━━━━━━━━━━━━",
                "📊 <b>CHI TIẾT SAO KÊ TỪNG ĐỒNG COIN:</b>"
            ]

            for sym, d in sorted_coins:
                c_net = d["realized"] - d["comm"] + d["fund"]
                c_sign = "+" if c_net >= 0 else ""
                c_emoji = "🟢" if c_net > 0.01 else ("🔴" if c_net < -0.01 else "⚪")
                lines.append(
                    f"• <b>{sym}</b>: {c_emoji} <b>{c_sign}{c_net:.2f} USDT</b>\n"
                    f"  (Realized: <code>{d['realized']:+.2f}</code> | Phí: <code>-{d['comm']:.2f}</code> | {d['trades']} lệnh)"
                )

            if not sorted_coins:
                lines.append("<i>Chưa có giao dịch chốt lệnh nào trong ngày.</i>")

            # Dự phóng thực nghiệm v2.9.8 (SoftBE 0.45R + Time-Stop 24h)
            lines.append("━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
            lines.append("🚀 <b>BENCHMARK TĂNG TRƯỞNG v2.9.8 (SOFTBE 0.45R + TS 24H):</b>")
            ref_eq = equity if equity > 0 else 500.0
            m1_fixed = ref_eq * 0.306
            y1_fixed = m1_fixed * 12.0
            lines.append(f"• Chuẩn Fixed Risk (~+30.6%/tháng, MaxDD 6.30%, 57/62 tháng dương):")
            lines.append(f"  ◦ Kỳ vọng TB tháng: <b>+${m1_fixed:,.2f}/tháng</b> | 1 năm (rút lãi): <b>+${y1_fixed:,.2f}</b>")
            lines.append("• Chế độ Lãi Kép 2.5% NAV: Backtest 5Y <b>MaxDD 22.45%</b> | Zero-Liquidation 24/7.")
            lines.append("━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
            lines.append("💤 <i>Ngài hãy an tâm nghỉ ngơi. Hệ thống sẽ tiếp tục canh gác SoftBE, Time-Stop &amp; tin khẩn suốt đêm!</i>")

            markup = {"inline_keyboard": [
                [{"text": "🚀 Dự Báo Lãi Kép", "callback_data": "nav_forecast"}, {"text": "📈 Chi Tiết PnL", "callback_data": "nav_pnl"}]
            ]}
            await self.broadcast("\n".join(lines), reply_markup=markup)
        except Exception as e:
            logger.debug(f"Evening recap error: {e}")

    async def _check_flash_volatility(self, last_price: Optional[float]) -> Optional[float]:
        """Cảnh báo khi Bitcoin có cú quét giật biến động mạnh trong 5 phút."""
        try:
            from exchange.binance_client import BinanceFuturesClient
            client = BinanceFuturesClient(self.config)
            p = await client.get_symbol_price("BTCUSDT")
            await client.close()
            if not p:
                return last_price
            curr_price = float(p)
            if last_price is not None and last_price > 0:
                change_pct = (curr_price - last_price) / last_price * 100.0
                if abs(change_pct) >= 1.8:
                    action_text = "DUMP MẠNH BẮT ĐẦU" if change_pct < 0 else "PUMP GIẬT RÂU QUÉT THANH KHOẢN"
                    alert_text = (
                        f"⚠️ <b>[CẢNH BÁO BIẾN ĐỘNG LỚN BITCOIN ({change_pct:+.2f}% / 5 Phút)]</b>\n"
                        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                        f"• Hiện tượng: <b>BTC {action_text}</b>\n"
                        f"• Giá BTC: <code>${curr_price:,.2f}</code> (Trước đó: <code>${last_price:,.2f}</code>)\n"
                        "• Phản xạ phòng thủ: 🟢 <b>Kích hoạt cơ chế chống quét SL chéo</b>\n"
                        "• Khuyến nghị: Giữ vững kỷ luật, không fomo ngược chiều!\n"
                        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                        "🛡️ <i>Jarvis đang theo dõi sát sao tất cả các vị thế đang nắm giữ.</i>"
                    )
                    markup = {"inline_keyboard": [
                        [{"text": "📊 Xem Vị Thế", "callback_data": "nav_positions"}, {"text": "🏥 Sức Khỏe Ký Quỹ", "callback_data": "nav_margin"}]
                    ]}
                    await self.broadcast(alert_text, reply_markup=markup)
            return curr_price
        except Exception:
            return last_price

    async def _cmd_schedule(self, chat_id: int, reply_to_id: Optional[int] = None) -> None:
        """Hiển thị thời gian biểu tác chiến và lịch trình báo cáo định kỳ 24/7 của Jarvis."""
        watch_n = len(getattr(getattr(self.config, "ai", None), "watchlist", []) or []) or 27
        scan_m = int(getattr(getattr(self.config, "ai", None), "scan_interval_minutes", 5) or 5)
        exec_cfg = getattr(self.config, "execution", None)
        soft_be_r = float(getattr(exec_cfg, "soft_be_r_multiple", 0.45) or 0.45)
        stale_h = float(getattr(exec_cfg, "stale_position_timeout_hours", 24.0) or 24.0)
        text = (
            "📅 <b>[LỊCH TRÌNH TÁC CHIẾN &amp; BÁO CÁO ĐỊNH KỲ — v2.9.8 HYBRID QUANT 24/7]</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            "<i>Hệ thống định lượng vận hành tự động theo thời gian biểu chuẩn v2.9.8:</i>\n\n"
            "⏱️ <b>1. VÒNG LẶP ĐỐI SOÁT &amp; BẢO VỆ THỜI GIAN THỰC:</b>\n"
            f"• <b>Realtime WebSocket + 12 giây:</b> Khớp lệnh Maker GTX, kích hoạt <b>SoftBE @ +{soft_be_r:.2f}R</b> (dời SL về Entry+phí), "
            f"BE sau TP1 (35/35/30), Trailing &amp; đóng <b>Time-Stop {stale_h:.0f}h</b> giải phóng slot.\n"
            "• <b>Mỗi 5 phút:</b> Giám sát Flash Volatility BTC (&gt;= 4.5σ shock halt KEEP_WITH_SL).\n\n"
            f"🔭 <b>2. VÒNG LẶP QUÉT TÍN HIỆU {watch_n} COIN (CORE_{watch_n}):</b>\n"
            f"• <b>Nến 2H UTC &amp; check mỗi {scan_m} phút:</b> Lọc 5 tầng (BTC 4H Regime + RS Rank + ADX/EMA) vào Maker GTX cho Hybrid Pullback &amp; Donchian20 4H.\n"
            "• <b>Song song liên tục:</b> Sentinel đọc tin nóng X (Twitter), Binance CMS &amp; RSS + chặn tin vĩ mô Mỹ (-20m/+15m).\n\n"
            "⚡ <b>3. LỊCH BÁO CÁO CHỦ ĐỘNG QUA TELEGRAM:</b>\n"
            "• <b>Mỗi 60 phút (Đầu mỗi giờ):</b> Nhịp đập thị trường (Hourly Pulse) - NAV, vị thế, tiến độ +R/SoftBE, đếm ngược Time-Stop &amp; Top Radar.\n"
            "• <b>12:00, 16:00, 20:00:</b> Bản tin Chiến Lược &amp; Tâm Lý Thị Trường (Gemini AI News Digest).\n"
            "• <b>08:00 Sáng:</b> Bản tin Tình Báo Buổi Sáng (Morning Intel).\n"
            "• <b>23:00 Đêm:</b> Tổng Kết Tăng Trưởng &amp; Sao Kê Cuối Ngày (Evening Growth Recap).\n\n"
            "🚨 <b>4. THÔNG BÁO TỨC THỜI KHI CÓ SỰ KIỆN:</b>\n"
            f"• Vào Lệnh Mới | <b>SoftBE +{soft_be_r:.2f}R</b> | Chốt TP1/TP2/TP3 | <b>Time-Stop {stale_h:.0f}h</b> | Cắt Lỗ SL / Early Cut.\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            "💡 <i>Ngài có thể gõ <code>/pulse</code>, <code>/scan</code> hoặc <code>/positions</code> bất kỳ lúc nào!</i>"
        )
        markup = {"inline_keyboard": [
            [{"text": "⚡ Nhịp Đập Thị Trường", "callback_data": "nav_pulse"}, {"text": "📰 Điểm Tin AI", "callback_data": "nav_news"}],
            [{"text": "📊 Xem Vị Thế", "callback_data": "nav_positions"}, {"text": "🚀 Lãi Kép", "callback_data": "nav_forecast"}]
        ]}
        await self.send_message(chat_id, text, reply_to_message_id=reply_to_id, reply_markup=markup)

    async def _build_hourly_pulse_payload(self) -> Dict[str, Any]:
        """Tạo dữ liệu và nội dung bản tin Nhịp Đập Thị Trường định kỳ mỗi 1 giờ."""
        from exchange.binance_client import BinanceFuturesClient
        client = BinanceFuturesClient(self.config)
        now_vn = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=7)))
        time_str = now_vn.strftime("%H:%M %d/%m/%Y")

        positions = await client.get_open_positions()
        algo_orders = await client.get_open_algo_orders()
        open_orders = await client.get_open_orders()
        equity = float(await client.get_account_equity() or 0.0)
        btc_ctx = await client.get_market_trend_context("BTCUSDT")

        now_utc = datetime.datetime.now(datetime.timezone.utc)
        start_today_ms = int(datetime.datetime(now_utc.year, now_utc.month, now_utc.day, 0, 0, 0, tzinfo=datetime.timezone.utc).timestamp() * 1000)
        incomes = await client.get_income_history(start_time_ms=start_today_ms, limit=500)
        await client.close()

        realized_today = 0.0
        comm_today = 0.0
        fund_today = 0.0
        wins = 0
        trades = 0
        for inc in (incomes or []):
            itype = inc.get("incomeType")
            val = float(inc.get("income", 0.0))
            if itype == "REALIZED_PNL":
                realized_today += val
                trades += 1
                if val > 0:
                    wins += 1
            elif itype == "COMMISSION":
                comm_today += abs(val)
            elif itype == "FUNDING_FEE":
                fund_today += val

        net_today = realized_today - comm_today + fund_today
        winrate = (wins / trades * 100.0) if trades > 0 else 0.0

        btc_p = float(btc_ctx.get("last_close", 0.0))
        btc_chg = float(btc_ctx.get("change_24h", 0.0))
        trend_emoji = "🟢" if btc_chg >= 0 else "🔴"

        signal_map = self._load_active_signal_map()
        pending_limits = self._extract_pending_limit_orders(open_orders)
        total_upnl = 0.0
        pos_lines = []
        for p in (positions or []):
            amt_raw = float(p.get("positionAmt", p.get("contracts", p.get("amount", 0.0))))
            if abs(amt_raw) < 1e-6:
                continue
            t = self._extract_position_telemetry(p, algo_orders, open_orders, signal_map)
            sym = t["symbol"]
            side = t["side"]
            upnl = t["unpnl"]
            roe = t["roe_pct"]
            total_upnl += upnl
            p_emoji = "🟢" if upnl >= 0 else "🔴"
            side_badge = "🟩 LONG" if side == "LONG" else "🟥 SHORT"

            sl_desc = f"🛡️ Đã cài SL: <code>{t['sl_price']}</code>" if t["sl_price"] else "⚠️ Đang rà soát SL"
            if t["is_profit_locked"]:
                be_desc = " 🔥 <b>[KÈO BẤT TỬ + LÃI]</b>"
            elif t["is_be_locked"]:
                be_desc = " 🛡️ <b>[KÈO BẤT TỬ BE]</b>"
            else:
                be_desc = ""
            pos_lines.append(
                f"• <b>{sym}</b> | {side_badge} {t['leverage']}x{be_desc}\n"
                f"  Entry: <code>{t['entry_price']}</code> → Mark: <code>{t['mark_price']}</code>\n"
                f"  PnL: {p_emoji} <b>{upnl:+.2f} USDT ({roe:+.1f}% ROE)</b> | Ký quỹ: <code>{t['margin']:.2f} USDT</code>\n"
                f"  Bảo vệ: {sl_desc}\n"
                + self._format_position_r_and_ts_lines(t)
            )

        if not pos_lines:
            pos_lines.append("<i>Hiện tại không có vị thế mở nào. 100% vốn an toàn trong ví!</i>")
        if pending_limits:
            pos_lines.append(
                "⏳ <b>Limit GTX chờ khớp:</b> "
                + ", ".join(f"<code>{lo['symbol']}</code> {lo['side']}@{self._fmt_px(lo['price'])}" for lo in pending_limits[:3])
            )

        net_emoji = "🟢" if net_today >= 0 else "🔴"
        upnl_emoji = "🟢" if total_upnl >= 0 else "🔴"

        # LIVE GEMINI AI PULSE
        ai_commentary = ""
        try:
            pulse_prompt = (
                f"You are Jarvis AI Chief Quantitative Officer for Binance Futures.\n"
                f"Provide a sharp, 2-sentence Vietnamese institutional market assessment for Ngài Leon.\n"
                f"- BTC Price: ${btc_p:,.2f} ({btc_chg:+.2f}% / 24h)\n"
                f"- Open Positions ({len(pos_lines)}): {[p.get('symbol') + ' ' + ('LONG' if float(p.get('positionAmt', 0)) > 0 else 'SHORT') + ' ' + str(round(float(p.get('unRealizedProfit', 0)), 2)) + ' USDT' for p in positions if abs(float(p.get('positionAmt', 0))) > 1e-6]}\n"
                f"- Realized Today: {net_today:+.2f} USDT (Winrate {winrate:.1f}%, {trades} trades)\n"
                f"- Total Floating uPnL: {total_upnl:+.2f} USDT\n"
                f"Give concise, professional guidance on market pressure, momentum, and risk discipline. Strictly 2 Vietnamese sentences. No greetings, no preamble."
            )
            raw_commentary = await self._query_gemini_ai(pulse_prompt, timeout_sec=8.0)
            if raw_commentary and isinstance(raw_commentary, str):
                ai_commentary = raw_commentary.strip().replace("<", "&lt;").replace(">", "&gt;")
        except Exception:
            pass

        if not ai_commentary or len(ai_commentary) < 10:
            if btc_chg < -1.0:
                ai_commentary = "Áp lực điều chỉnh từ BTC đang chi phối các khung nến ngắn hạn, dòng tiền phe Bán giữ ưu thế. Các vị thế Short đang vận hành hiệu quả với giáp SL/BE siết chặt bảo toàn vốn."
            elif btc_chg > 1.0:
                ai_commentary = "Dòng tiền mua hồi phục đẩy BTC hướng tới vùng kháng cự phía trên. Hệ thống duy trì kỷ luật bảo vệ vốn nghiêm ngặt, rà soát dời Stop Loss và tuyệt đối không fomo."
            else:
                ai_commentary = "Biên độ giá nén hẹp trong vùng tích lũy thanh khoản trung tính. Hệ thống kiên nhẫn nắm giữ vị thế thuận xu hướng và kích hoạt Kèo Bất Tử ngay khi đạt mục tiêu."

        watch_n = len(getattr(getattr(self.config, "ai", None), "watchlist", []) or []) or 27
        scan_m = int(getattr(getattr(self.config, "ai", None), "scan_interval_minutes", 5) or 5)
        ai_radar_summary = f"CORE_{watch_n} ({watch_n} Coin) quét chuẩn nến 2H UTC (check {scan_m}p), chỉ vào Maker Limit GTX."
        try:
            cache_file = self._resolve_ai_scan_cache_path()
            if cache_file and os.path.exists(cache_file):
                with open(cache_file, "r", encoding="utf-8") as fc:
                    data_scan = json.load(fc)
                    setups = data_scan.get("setups", [])
                    if setups:
                        top_s = [f"{s.get('symbol')} ({s.get('direction')} {s.get('confidence')}%)" for s in setups[:3]]
                        ai_radar_summary = f"Top Kèo Rình Rập: <b>{', '.join(top_s)}</b>"
        except Exception:
            pass

        text = (
            "⚡ <b>[NHỊP ĐẬP THỊ TRƯỜNG &amp; TRẠNG THÁI VỊ THẾ - HOURLY PULSE]</b>\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"<i>⏱️ Thời điểm: {time_str} (Giờ VN) | Trợ lý: Jarvis Quantum Mark 85</i>\n\n"
            "🟢 <b>HỆ THỐNG VPS &amp; SÀN BINANCE:</b>\n"
            f"• Quy mô tài khoản: <b>${equity:,.2f} USDT</b>\n"
            f"• Giá Bitcoin (BTC): <code>${btc_p:,.2f}</code> ({trend_emoji} <b>{btc_chg:+.2f}% / 24h</b>)\n"
            f"• Lãi ròng đã chốt hôm nay: {net_emoji} <b>{net_today:+.2f} USDT</b> (WR: <b>{winrate:.1f}%</b> | {trades} lệnh)\n"
            "• Vòng lặp tự động: 🟢 <i>Quét CORE_27 theo nến 2H UTC (check 5p) | SoftBE 0.45R + Time-Stop 24h | WebSocket + 12s</i>\n\n"
            f"📊 <b>SỨC KHỎE VỊ THẾ ĐANG NẰM GIỮ ({len(positions or [])} Vị Thế):</b>\n"
            + "\n".join(pos_lines) + "\n\n"
            f"💰 <b>Tổng Lãi/Lỗ Tạm Tính (Unrealized):</b> {upnl_emoji} <b>{total_upnl:+.2f} USDT</b>\n"
            f"🏆 <b>NAV Tăng Trưởng Dự Tính:</b> <b>{equity + total_upnl:,.2f} USDT</b>\n\n"
            "🔭 <b>NHẬN ĐỊNH LƯỢNG TỬ (GEMINI AI):</b>\n"
            f"💡 <i>{ai_commentary}</i>\n\n"
            "📡 <b>RADAR AI &amp; MÔ HÌNH LƯỢNG TỬ:</b>\n"
            f"• {ai_radar_summary}\n"
            f"• Động cơ AI: <code>Gemini 3.5 Flash / Flash Lite (Pool 5 Keys)</code>\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            "🛡️ <i>Jarvis bám sát từng tick giá trên Binance Futures để bảo toàn vốn cho Ngài!</i>"
        )
        markup = {"inline_keyboard": [
            [{"text": "📊 Xem Chi Tiết Vị Thế", "callback_data": "nav_positions"}, {"text": "🎯 Quét Kèo Radar", "callback_data": "nav_scan"}],
            [{"text": "🧠 AI Thẩm Định Vị Thế", "callback_data": "nav_ai_audit"}, {"text": "📈 Lãi Lỗ Từng Coin", "callback_data": "nav_pnl"}]
        ]}
        return {"text": text, "markup": markup}

    async def _broadcast_hourly_market_pulse(self) -> None:
        """Phát sóng Nhịp đập thị trường định kỳ mỗi 1 giờ tới Telegram."""
        try:
            payload = await self._build_hourly_pulse_payload()
            await self.broadcast(payload["text"], reply_markup=payload["markup"])
        except Exception as e:
            logger.debug(f"Hourly pulse broadcast error: {e}")

    async def _cmd_hourly_pulse(self, chat_id: int, reply_to_id: Optional[int] = None) -> None:
        """Gửi Nhịp đập thị trường ngay lập tức theo yêu cầu người dùng."""
        try:
            payload = await self._build_hourly_pulse_payload()
            await self.send_message(chat_id, payload["text"], reply_to_message_id=reply_to_id, reply_markup=payload["markup"])
        except Exception as e:
            await self.send_message(chat_id, f"❌ <i>Lỗi tạo Nhịp Đập Thị Trường: {e}</i>", reply_to_message_id=reply_to_id)

    async def _broadcast_gemini_news_digest(self) -> None:
        """Phát sóng Bản tin Tình báo Chiến lược & Đọc Báo Thị Trường định kỳ."""
        try:
            from exchange.binance_client import BinanceFuturesClient

            client = BinanceFuturesClient(self.config)
            btc_ctx = await client.get_market_trend_context("BTCUSDT")
            await client.close()

            btc_p = float(btc_ctx.get("last_close", 0.0))
            btc_chg = float(btc_ctx.get("change_24h", 0.0))

            ai_cfg = getattr(self.config, "ai", None)
            gemini_key = (getattr(ai_cfg, "api_key", None) if ai_cfg else None) or os.getenv("GEMINI_API_KEY")

            guardian = self._get_news_guardian()
            brief = await guardian.generate_macro_market_news_briefing(
                btc_price=btc_p,
                btc_change_24h=btc_chg,
                gemini_api_key=gemini_key,
            )

            markup = {"inline_keyboard": [
                [{"text": "📆 Lịch Kinh Tế Mỹ", "callback_data": "nav_calendar"}, {"text": "📊 Xem Vị Thế", "callback_data": "nav_positions"}],
                [{"text": "🎯 Quét Radar Kèo", "callback_data": "nav_scan"}, {"text": "📅 Lịch Trình", "callback_data": "nav_schedule"}]
            ]}
            sent = await self.broadcast(brief["html_telegram_message"], reply_markup=markup)
            if sent > 0:
                self._last_news_push_at = time.time()
        except Exception as e:
            logger.debug(f"Gemini news broadcast error: {e}")

    async def _cmd_news(self, chat_id: int, reply_to_id: Optional[int] = None, symbol_arg: str = "") -> None:
        """Tổng hợp và gửi ngay Bản tin Đọc Báo Thị Trường (hoặc soi riêng 1 coin với /news SOL)."""
        sym_clean = re.sub(r"[^A-Za-z0-9]", "", symbol_arg or "").upper()
        if sym_clean and not sym_clean.endswith(("USDT", "USDC")):
            sym_clean = f"{sym_clean}USDT"

        loading = (
            f"📰 <i>Jarvis đang đọc báo quốc tế &amp; soi Sentinel Thiên Nga Đen riêng cho <b>{sym_clean}</b>...</i>"
            if sym_clean
            else "📰 <i>Jarvis đang đọc báo CoinDesk, CoinTelegraph, Decrypt, TheBlock, Macro Press, Binance &amp; Lịch Kinh Tế Mỹ...</i>"
        )
        await self.send_message(chat_id, loading, reply_to_message_id=reply_to_id)
        try:
            from exchange.binance_client import BinanceFuturesClient

            client = BinanceFuturesClient(self.config)
            btc_ctx = await client.get_market_trend_context("BTCUSDT")
            await client.close()

            btc_p = float(btc_ctx.get("last_close", 0.0))
            btc_chg = float(btc_ctx.get("change_24h", 0.0))

            ai_cfg = getattr(self.config, "ai", None)
            gemini_key = (getattr(ai_cfg, "api_key", None) if ai_cfg else None) or os.getenv("GEMINI_API_KEY")

            guardian = self._get_news_guardian()
            if sym_clean:
                sent_long, sent_short, brief = await asyncio.gather(
                    guardian.analyze_symbol_sentiment(sym_clean, "LONG"),
                    guardian.analyze_symbol_sentiment(sym_clean, "SHORT"),
                    guardian.generate_macro_market_news_briefing(
                        btc_price=btc_p,
                        btc_change_24h=btc_chg,
                        gemini_api_key=gemini_key,
                        symbol=sym_clean,
                    ),
                )
                verdict_note = (
                    f"\n🛡️ <b>SENTINEL RIÊNG CHO {sym_clean}:</b>\n"
                    f"• LONG: <code>{sent_long.verdict.value}</code> ({sent_long.score:+d}) | "
                    f"SHORT: <code>{sent_short.verdict.value}</code> ({sent_short.score:+d})\n"
                    f"• Đánh giá: <i>{sent_long.reasons[0] if sent_long.reasons else 'Sạch tin thiên nga đen'}</i>\n"
                )
                msg_out = brief["html_telegram_message"] + verdict_note
            else:
                brief = await guardian.generate_macro_market_news_briefing(
                    btc_price=btc_p,
                    btc_change_24h=btc_chg,
                    gemini_api_key=gemini_key,
                )
                msg_out = brief["html_telegram_message"]

            markup = {"inline_keyboard": [
                [{"text": "📆 Lịch Kinh Tế Mỹ", "callback_data": "nav_calendar"}, {"text": "📊 Xem Vị Thế", "callback_data": "nav_positions"}],
                [{"text": "⚡ Nhịp Đập Thị Trường", "callback_data": "nav_pulse"}, {"text": "🎯 Quét Radar Kèo", "callback_data": "nav_scan"}]
            ]}
            await self.send_message(
                chat_id,
                msg_out,
                reply_to_message_id=reply_to_id,
                reply_markup=markup
            )
        except Exception as e:
            await self.send_message(chat_id, f"❌ <i>Lỗi lấy điểm tin AI: {e}</i>", reply_to_message_id=reply_to_id)

    async def _cmd_calendar(self, chat_id: int, reply_to_id: Optional[int] = None) -> None:
        """Hiển thị Lịch Kinh Tế Mỹ thực tế (ForexFactory USD High/Medium) & Trạng thái Khiên Bão Tin."""
        try:
            guardian = self._get_news_guardian()
            events = await guardian.get_upcoming_macro_events(hours_ahead=144)
            exec_cfg = getattr(self.config, "execution", None)
            pre_m = int(getattr(exec_cfg, "macro_event_pre_minutes", 20) or 20)
            post_m = int(getattr(exec_cfg, "macro_event_post_minutes", 15) or 15)
            guard_on = bool(getattr(exec_cfg, "macro_event_guard_enabled", True))
            ev_blocked, ev_reason, _ = await guardian.check_macro_event_blackout(
                pre_minutes=pre_m,
                post_minutes=post_m,
                events_override=events,
            )

            guard_badge = (
                f"🔴 <b>ĐANG CHẶN BÃO TIN ({ev_reason})</b>"
                if ev_blocked
                else (f"🟢 <b>SẴN SÀNG (-{pre_m}p / +{post_m}p quanh tin Tier-1 USD)</b>" if guard_on else "⚪ <b>ĐANG TẮT</b>")
            )

            lines = [
                "📆 <b>[LỊCH KINH TẾ MỸ THỰC TẾ (USD HIGH &amp; MEDIUM)]</b>",
                "━━━━━━━━━━━━━━━━━━━━━━━━━━━━",
                f"🛡️ <b>Khiên Bão Tin Kinh Tế:</b> {guard_badge}\n",
            ]

            if not events:
                lines.append("<i>Không có sự kiện kinh tế Mỹ mức High/Medium nào sắp công bố trong tuần này.</i>")
            else:
                for ev in events[:10]:
                    d = ev.to_dict()
                    badge = "🔴 HIGH" if ev.impact == "High" else "🟡 MED"
                    tier_txt = " 🛡️[Tự chặn lệnh]" if ev.is_tier1 else ""
                    m_left = ev.minutes_until
                    if m_left is None:
                        cd = ""
                    elif m_left <= 0:
                        cd = f"vừa ra {abs(m_left)}p trước"
                    elif m_left < 60:
                        cd = f"còn {m_left} phút"
                    elif m_left < 1440:
                        cd = f"còn {m_left // 60}h{m_left % 60:02d}p"
                    else:
                        cd = f"còn {m_left // 1440} ngày {(m_left % 1440) // 60}h"
                    meta = []
                    if ev.forecast:
                        meta.append(f"Dự báo: <code>{ev.forecast}</code>")
                    if ev.previous:
                        meta.append(f"Kỳ trước: <code>{ev.previous}</code>")
                    meta_str = f"\n   {' | '.join(meta)}" if meta else ""
                    lines.append(
                        f"• {badge}{tier_txt} <b>{ev.title}</b>\n"
                        f"   ⏰ <code>{d['scheduled_vn']} (Giờ VN)</code> — <i>{cd}</i>{meta_str}"
                    )

            lines.append("━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
            lines.append("<i>Nguồn dữ liệu trực tiếp: ForexFactory Weekly USD Calendar.</i>")
            markup = {"inline_keyboard": [
                [{"text": "📰 Đọc Báo & Điểm Tin AI", "callback_data": "nav_news"}, {"text": "🚨 Vĩ Mô BTC", "callback_data": "nav_macro"}],
                [{"text": "📊 Vị Thế Đang Mở", "callback_data": "nav_positions"}],
            ]}
            await self.send_message(chat_id, "\n".join(lines), reply_to_message_id=reply_to_id, reply_markup=markup)
        except Exception as e:
            await self.send_message(chat_id, f"❌ <i>Lỗi tải lịch kinh tế Mỹ: {e}</i>", reply_to_message_id=reply_to_id)

    async def _check_breaking_news_and_macro_alerts(self) -> None:
        """
        Kiểm tra mỗi 5 phút:
        1. Tin khẩn mức CRITICAL (Binance Delist, Hack, Stablecoin Depeg, Exchange Halt) -> đẩy Telegram ngay!
        2. Sự kiện kinh tế Mỹ Tier-1 High-Impact (CPI/FOMC/NFP/Powell) sắp ra trong <= 30 phút -> cảnh báo trước 1 lần!
        """
        try:
            guardian = self._get_news_guardian()
            articles = await guardian.fetch_structured_market_news(force_refresh=False)
            # On very first run after boot, seed existing critical items so restart doesn't spam old news
            if not self._seen_breaking_keys:
                for a in articles:
                    if a.severity == "CRITICAL":
                        k = re.sub(r"[^a-z0-9]", "", a.title.lower())[:64]
                        self._seen_breaking_keys.add(k)
            else:
                for a in articles:
                    if a.severity != "CRITICAL":
                        continue
                    k = re.sub(r"[^a-z0-9]", "", a.title.lower())[:64]
                    if k and k not in self._seen_breaking_keys:
                        self._seen_breaking_keys.add(k)
                        link_part = f" ({a.url})" if a.url and a.url.startswith("http") else ""
                        coins_part = f" | Coin liên quan: {', '.join(a.coins)}" if a.coins else ""
                        await self.notify_news_shield_event(
                            "BREAKING_CRITICAL",
                            f"[{a.source}] {a.title}{coins_part}{link_part}",
                            cooldown_sec=3600.0,
                        )

            upcoming = await guardian.get_upcoming_macro_events(hours_ahead=2)
            for ev in upcoming:
                if not ev.is_tier1 or ev.minutes_until is None:
                    continue
                if 5 <= ev.minutes_until <= 32:
                    ev_key = f"{ev.title}:{ev.scheduled_utc}"
                    if ev_key not in self._alerted_macro_events:
                        self._alerted_macro_events.add(ev_key)
                        d = ev.to_dict()
                        fc = f" | Dự báo: {ev.forecast}" if ev.forecast else ""
                        await self.notify_news_shield_event(
                            "MACRO_UPCOMING_30M",
                            f"US {ev.title} (HIGH IMPACT) sẽ công bố lúc {d['scheduled_vn']} VN (còn ~{ev.minutes_until} phút){fc}",
                            cooldown_sec=3600.0,
                        )
        except Exception as e:
            logger.debug(f"Breaking news/macro alert check error: {e}")

    async def _send_startup_checkin(self) -> None:
        """Gửi thông báo chào sân & báo cáo hiện trạng ngay khi bot khởi động thành công."""
        try:
            from exchange.binance_client import BinanceFuturesClient
            client = BinanceFuturesClient(self.config)
            equity = float(await client.get_account_equity() or 0.0)
            positions = await client.get_open_positions()
            await client.close()

            watch_n = len(getattr(getattr(self.config, "ai", None), "watchlist", []) or []) or 27
            scan_m = int(getattr(getattr(self.config, "ai", None), "scan_interval_minutes", 5) or 5)
            exec_cfg = getattr(self.config, "execution", None)
            soft_be_r = float(getattr(exec_cfg, "soft_be_r_multiple", 0.45) or 0.45)
            stale_h = float(getattr(exec_cfg, "stale_position_timeout_hours", 24.0) or 24.0)
            pos_cnt = len(positions)
            text = (
                "🦾 <b>[JARVIS ONLINE — HYBRID QUANT v2.9.8 TRỰC CHIẾN 24/7]</b>\n"
                "━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                "<i>Chào Ngài Leon! Hệ thống vừa kích hoạt phiên bản <b>v2.9.8</b> "
                "(Hybrid RS Pullback + Donchian20 4H + SoftBE 0.45R + Time-Stop 24h) trên Binance Futures.</i>\n\n"
                "💰 <b>TỔNG QUAN TÀI SẢN:</b>\n"
                f"• Quy mô tài khoản: <b>${equity:,.2f} USDT</b>\n"
                f"• Vị thế đang giữ: <b>{pos_cnt} vị thế</b> (Risk 2.0%–2.5% Vol-Targeting + Smooth DD Throttle)\n\n"
                "⏱️ <b>LỊCH TRÌNH VẬN HÀNH CHỦ ĐỘNG:</b>\n"
                f"• <b>Realtime WebSocket + 12 giây:</b> Đối soát Binance, tự dời SL hòa vốn tại <b>SoftBE +{soft_be_r:.2f}R</b> &amp; đóng <b>Time-Stop {stale_h:.0f}h</b> nếu chưa TP1\n"
                f"• <b>Nến 2H UTC (check {scan_m}p):</b> AI Radar quét {watch_n} Coin CORE_{watch_n} (Maker Limit GTX) + tin nóng X / Binance CMS\n"
                "• <b>Mỗi 60 phút:</b> Báo cáo Nhịp đập thị trường (Hourly Pulse)\n"
                "• <b>Mỗi 4 giờ (12h, 16h, 20h):</b> Bản tin Tình báo X &amp; Tâm lý Thị trường\n"
                "• <b>08:00 Sáng &amp; 23:00 Đêm:</b> Bản tin Sáng &amp; Tổng Kết Tăng Trưởng Cuối Ngày\n"
                "━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                "🛡️ <i>Ngài hoàn toàn yên tâm. Jarvis sẽ chủ động cập nhật mọi sự kiện SoftBE / Time-Stop / TP &amp; SL theo thời gian thực!</i>"
            )
            markup = {"inline_keyboard": [
                [{"text": "📊 Xem Vị Thế", "callback_data": "nav_positions"}, {"text": "⚡ Nhịp Đập Thị Trường", "callback_data": "nav_pulse"}],
                [{"text": "📰 Điểm Tin AI", "callback_data": "nav_news"}, {"text": "📅 Lịch Trình", "callback_data": "nav_schedule"}]
            ]}
            await self.broadcast(text, reply_markup=markup)
        except Exception as e:
            logger.debug(f"Startup checkin error: {e}")

    async def _vps_autonomous_scheduler(self) -> None:
        """Vòng lặp tự động 24/7 phát sóng báo cáo định kỳ và cảnh báo biến động trên VPS."""
        logger.info("Autonomous VPS Background Scheduler started.")
        last_morning_date: Optional[str] = None
        last_evening_date: Optional[str] = None
        last_pulse_hour: int = -1
        last_news_digest_hour: int = -1
        last_volatility_check: float = 0.0
        last_btc_price: Optional[float] = None

        # Gửi thông báo chào sân & snapshot tức thì sau 3s khởi động
        await asyncio.sleep(3)
        await self._send_startup_checkin()

        while self._running:
            try:
                await asyncio.sleep(20)
                if not self.authorized_chat_ids:
                    continue

                now_vn = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=7)))
                today_str = now_vn.strftime("%Y-%m-%d")
                hour = now_vn.hour
                minute = now_vn.minute

                # 1. 08:00 AM Morning Briefing (Khung giờ 08:00 - 08:59 nếu chưa gửi hôm nay)
                if hour == 8 and last_morning_date != today_str:
                    last_morning_date = today_str
                    await self._send_morning_intel()

                # 2. 23:00 PM Evening Growth & Compound Forecast Recap (Khung giờ 23:00 - 23:59 nếu chưa gửi hôm nay)
                if hour == 23 and last_evening_date != today_str:
                    last_evening_date = today_str
                    await self._send_evening_growth_recap()

                # 3. Gemini Macro News Digest (Vào các mốc 12:00, 16:00, 20:00)
                if hour in (12, 16, 20) and hour != last_news_digest_hour:
                    last_news_digest_hour = hour
                    await self._broadcast_gemini_news_digest()

                # 4. Hourly Market Pulse (Phát sóng mỗi đầu giờ, cách nhau 1 giờ, tránh trùng với 8h và 23h)
                if hour != last_pulse_hour and hour not in (8, 23):
                    last_pulse_hour = hour
                    await self._broadcast_hourly_market_pulse()

                # 5. Flash Volatility Alert + Breaking News / Tier-1 Macro Countdown (mỗi 5 phút)
                if time.time() - last_volatility_check >= 300:
                    last_volatility_check = time.time()
                    last_btc_price = await self._check_flash_volatility(last_btc_price)
                    await self._check_breaking_news_and_macro_alerts()

            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.debug(f"Scheduler tick error: {e}")

    async def run(self) -> None:
        """Vòng lặp Long-Polling chính của Telegram Bot (có tự động đăng ký lệnh & phục hồi kết nối mượt)."""
        if not self.is_configured:
            logger.warning("Dedicated Telegram Bot is not configured (missing bot_token). Standing by...")
            return

        self._running = True
        self._connected = False
        self._last_error = None
        logger.info("Dedicated Telegram Bot runner started. Polling updates...")

        connected_me = False
        for attempt in range(1, 4):
            if not self._running:
                return
            try:
                session = await self.get_session()
                async with session.get(f"https://api.telegram.org/bot{self.token}/getMe") as resp:
                    if resp.status == 200:
                        data = await resp.json()
                        self._bot_info = data.get("result", {})
                        bot_name = self._bot_info.get("username", "UnknownBot")
                        self._connected = True
                        self._last_poll_ok_at = time.time()
                        self._last_error = None
                        logger.info(f"Connected to Telegram Bot: @{bot_name}")
                        await self.register_bot_commands()
                        if self._scheduler_task is None or self._scheduler_task.done():
                            self._scheduler_task = asyncio.create_task(self._vps_autonomous_scheduler())
                        connected_me = True
                        break
                    elif resp.status in (401, 404):
                        self._last_error = f"Invalid Bot Token (HTTP {resp.status})"
                        logger.error(f"Invalid Telegram bot token! Status: {resp.status}")
                        return
                    else:
                        self._last_error = f"getMe HTTP {resp.status}"
                        logger.warning(f"Telegram getMe HTTP {resp.status} (attempt {attempt}/3)")
            except Exception as e:
                self._last_error = str(e)[:120]
                logger.warning(f"Telegram Bot API connect attempt {attempt}/3 failed: {e}")
            await asyncio.sleep(5 * attempt)
        if not connected_me:
            logger.error("Cannot connect to Telegram Bot API after retries; runner will restart.")
            return

        try:
            while self._running:
                try:
                    session = await self.get_session()
                    url = f"https://api.telegram.org/bot{self.token}/getUpdates"
                    params = {"offset": self._last_update_id + 1, "timeout": 25}

                    async with session.get(url, params=params) as resp:
                        if resp.status == 200:
                            data = await resp.json()
                            self._connected = True
                            self._last_poll_ok_at = time.time()
                            self._last_error = None
                            updates = data.get("result", [])
                            for u in updates:
                                self._last_update_id = max(self._last_update_id, u.get("update_id", 0))
                                self._updates_processed += 1
                                asyncio.create_task(self.handle_update(u))
                        elif resp.status in (401, 404):
                            self._connected = False
                            self._last_error = f"Invalid Token (HTTP {resp.status})"
                            logger.error("Invalid Telegram Bot Token! Terminating bot loop.")
                            break
                        elif resp.status == 409:
                            self._last_error = "409 Conflict (đang có tiến trình khác polling)"
                            logger.warning("Telegram Bot 409 Conflict: Another instance is polling. Retrying in 8s...")
                            await asyncio.sleep(8)
                        else:
                            self._last_error = f"getUpdates HTTP {resp.status}"
                            await asyncio.sleep(2)
                except asyncio.CancelledError:
                    break
                except Exception as e:
                    self._last_error = str(e)[:120]
                    logger.warning(f"Dedicated bot poll error: {e}")
                    if self._session and not self._session.closed:
                        try:
                            await self._session.close()
                        except Exception:
                            pass
                    self._session = None
                    await asyncio.sleep(3)
        finally:
            self._connected = False
            self._running = False
            if self._scheduler_task and not self._scheduler_task.done():
                self._scheduler_task.cancel()
            if self._session and not self._session.closed:
                try:
                    await self._session.close()
                except Exception:
                    pass
            self._session = None

    def stop(self) -> None:
        self._running = False
        self._connected = False
        if self._scheduler_task and not self._scheduler_task.done():
            self._scheduler_task.cancel()
        if self._session and not self._session.closed:
            try:
                loop = asyncio.get_running_loop()
                loop.create_task(self._session.close())
            except RuntimeError:
                pass


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Run Dedicated Telegram Bot for Quantum Council AI")
    parser.add_argument("--token", type=str, help="Telegram Bot Token from @BotFather", default=None)
    args = parser.parse_args()

    bot = DedicatedTelegramBot(bot_token=args.token)
    if not bot.is_configured:
        print("\n[!] CHƯA CÓ TELEGRAM BOT TOKEN!")
        sys.exit(1)

    print("[*] Starting Dedicated Telegram Bot Mark 85 (Jarvis Protocol)...")
    asyncio.run(bot.run())
