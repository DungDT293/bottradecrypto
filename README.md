# TELEGRAM BINANCE SIGNAL EXECUTOR (`v2.9.8 QUANTUM SUITE`)

[![Release Version](https://img.shields.io/badge/Release-v2.9.8%20Quantum%20Suite-blueviolet?style=for-the-badge&logo=rocket)](docs/QUANT_AUDIT_AND_NEW_ALPHA_REPORT_2026-12.md)
[![Execution Mode](https://img.shields.io/badge/Binance-Futures%20USD--M-F0B90B?style=for-the-badge&logo=binance)](exchange/binance_client.py)
[![AI Architecture](https://img.shields.io/badge/Dual--AI-Gemini%205--Key%20Pool%20(75%20RPM)-blue?style=for-the-badge&logo=google)](services/gemini_autonomous_trader.py)

> [!IMPORTANT]
> **Bản cập nhật mới nhất `v2.9.8` & Báo cáo Kiểm định Định lượng (12/2026):**
> - **Sửa lỗi vận hành `v2.9.8`:** Xác minh tin tức sốc (`HACK` / `DEPEG`) qua **Gemini API** (tránh tin giả `@whale_alert_io` cắt lệnh oan), tự động nhả khóa `VOLATILITY_HALT` khi hết cooldown (`risk/market_regime_shield.py`), và đồng bộ Bot Telegram `/scan` + `/status`.
> - **Kiểm định 5 năm thực tế & Chiến lược mới:** Xem toàn bộ báo cáo tại **[docs/QUANT_AUDIT_AND_NEW_ALPHA_REPORT_2026-12.md](docs/QUANT_AUDIT_AND_NEW_ALPHA_REPORT_2026-12.md)** và thư mục mã nguồn backtest **[research/quant_audit_2026_12/](research/quant_audit_2026_12/)**.

Hệ thống giao dịch định lượng bán tự động / tự động cho **Binance USD-M Futures**, gồm **Desktop App (Tauri + React + Python FastAPI)**, **Dual-AI (Google Gemini 5-Key Pool)**, **Dedicated Jarvis Telegram Bot (`v2.9.8`)**, và **bộ kiểm định backtest 5 năm chuẩn Zero-Lookahead** (`0.20%` round-trip phí + trượt giá + Funding thực tế).

---

## 📊 TỔNG HỢP KIỂM ĐỊNH ĐỊNH LƯỢNG (12/2026 — ZERO LOOKAHEAD)

Toàn bộ kết quả dưới đây đã trừ **`0.05%` trượt giá + `0.05%` taker fee mỗi chiều (`0.20% RT`)** và **Funding `0.03%/ngày`** (hoặc `fr_event` lịch sử Binance), phân tách chặt **In-Sample (`2021-12 → 2024-07`)** và **Out-of-Sample (`2024-07 → 2026-12`)**:

### 1. Bộ chiến lược cho vốn `$3,000 – $5,000+` (Đạt chuẩn triển khai)
| Chiến lược | Cấu hình cốt lõi | Lãi/tháng (5Y) | Kết quả 5Y (`$5,000` →) | MaxDD | Ghi chú kiểm định |
| :--- | :--- | :---: | :---: | :---: | :--- |
| **`Keltner 4H` (`tv=0.60`)** | `EMA20 ± 2.5*ATR4H`, trail `4.5*ATR`, `12` slot | **`+4.6% – +6.7%/mo`** | **`~$30,731`** (COMP) / `+$11,750` (FIX + Funding) | `~20–38%` | `17/18` coin dương, `PF 1.44` (`4H_CLOSE_ONLY`) |
| **`TSMOM-Top50` (`Blend[7,14,21,30]`)** | `L/S 1D` trên Top-50 coin, `Vol-Scaling` | **`+1.83%/mo`** | **`$11,531`** (`+$6,531` COMP + Funding) | **`17.6%`** | **`5/5` năm dương**, `PF 1.54`, ổn định nhất |
| `Hybrid + Donchian` *(bộ cũ v2.9.6)* | Logic cũ trong `playbook` | Âm | `PF 0.86 – 0.95` | — | **Đã gắn cảnh báo không dùng làm alpha chính** |

### 2. Kết quả nghiên cứu cho vốn nhỏ `$100` (`minNotional = $5 – $20`)
- **`TSMOM8 [7,14,21,30]` (`s=6, tv=0.8, cap=3.5x`):** Duy nhất sống khỏe và dương cả giai đoạn khó `2025-01 → 2026-12` (**`$100 → $148.85`**, `+48.85%`, thắng `346/699` ngày, `58` ngày ăn `>= +$3`); Full 5Y: **`$100 → $351.41 (+2.14%/mo, PF 1.26, MaxDD 45.4%)`**.
- **`QUANTUM-D` (`Top-100 Selective TSMOM + ER_4H + fr_z<2.2 + BTC Vol Shield`):** Full 5Y **`$100 → $880.78 (+3.70%/mo, PF 1.22, MaxDD 53.4%)`**, nhưng nếu khởi điểm `$100` đúng `2025-01` sẽ tụt về `$55.47` rồi kẹt ngưỡng `minNotional $5`.
- **Các nhóm ĐÃ TEST nhưng THẤT BẠI / CHÁY trên `$100`:** `Futures Grid Bot` (`9/9` cháy `$0.00`), `15m Pullback / VolComp / RSI-2` (`$9.40–$9.99`), `Asian Range Sweep / Breakout` (`$9.68–$9.92`), `1H VolComp / RSI-2 / StatArb` (`$9.26–$42.16`), `Donchian 4H`, `Bollinger 4H`, `SuperTrend 4H (3.0–3.5)`, `AI-Impulse Leader` (`PF 0.81–0.92`).

---

## 🏗️ KIẾN TRÚC HỆ THỐNG (`v2.9.8`)

```mermaid
flowchart TD
    subgraph Market ["1. Giám Sát & Quét Tín Hiệu 24/7"]
        A1["Binance USD-M Futures (15m/1H/4H/1D)"] --> S1["Bộ Lọc Kỹ Thuật & Regime Shield"]
        A2["Telegram Channels (MTProto Read-Only)"] --> S2["Parser Tất Định & Semantic Validator"]
        A3["Binance CMS + CoinTelegraph + Social Feed"] --> S3["News Guardian + Gemini Shock Verifier (v2.9.8)"]
    end

    subgraph AI ["2. Dual-AI Council & Risk Engine"]
        S1 & S2 --> D1["Gemini 5-Key Pool (75 RPM)"]
        D1 --> D2["Quantum Council + Risk Engine (Zero-Liquidation)"]
        S3 -->|"VETO Tin Thật / Bỏ Qua Tin Giả"| D2
    end

    subgraph Execution ["3. Khớp Lệnh & Bảo Vệ Vị Thế"]
        D2 --> E1["Safe Leverage Clamping + Duplicate Guard"]
        E1 --> E2["Market/Limit + Algo SL/TP Sàn + Auto-Clear Halt"]
    end

    subgraph Intel ["4. Jarvis Telegram Bot (v2.9.8)"]
        E2 --> G1["/scan (Hybrid + Donchian20 + AdminArch + Halt Banner)"]
        G1 --> G2["/status, /positions, /pnl, /pulse, /news, /audit"]
    end
```

### Các nâng cấp chính trên `v2.9.8`
1. **Gemini Shock Verifier (`services/market_sentiment_news_guardian.py`):** Tích hợp `_verify_shock_headlines_with_gemini()` với cache 1h và fail-open cho social chatter (`[TG @` / `[X @`) để tránh lệnh cắt oan từ tin giật gân.
2. **Tự động mở khóa Volatility Halt (`risk/market_regime_shield.py`):** `is_volatility_halt_active()` tự động gọi `clear_volatility_halt()` ngay khi hết thời gian cooldown.
3. **Jarvis Telegram Bot đồng bộ `v2.9.8` (`telegram/dedicated_bot.py`):** Cập nhật `/scan` và `/status` hiển thị banner cảnh báo `BOT TỰ ĐỘNG ĐANG TẠM KHÓA VÀO LỆNH` khi `VOLATILITY_HALT` đang bật.
4. **Cầu chì bảo vệ vốn & Zero-Liquidation (`risk/risk_engine.py`, `risk/market_regime_shield.py`):** Giới hạn đòn bẩy theo khoảng cách SL, lệnh Algo SL treo trực tiếp trên Binance, chống trùng symbol, và khóa thua lỗ ngày/chiến dịch.

---

## 📂 TÀI LIỆU & THƯ MỤC NGHIÊN CỨU

| Tài liệu / Thư mục | Nội dung |
| :--- | :--- |
| **[docs/QUANT_AUDIT_AND_NEW_ALPHA_REPORT_2026-12.md](docs/QUANT_AUDIT_AND_NEW_ALPHA_REPORT_2026-12.md)** | Báo cáo tổng hợp Audit 5 năm, bảng năm/quý/coin, stress test Funding và kết quả nghiên cứu vốn `$100` |
| **[docs/strategy_playbook/00_TONG_QUAN_CHIEN_LUOC.md](docs/strategy_playbook/00_TONG_QUAN_CHIEN_LUOC.md)** | Playbook chiến lược cũ (đã gắn cảnh báo tham chiếu báo cáo 12/2026) |
| **[docs/VPS_DEPLOYMENT_GUIDE.md](docs/VPS_DEPLOYMENT_GUIDE.md)** | Hướng dẫn triển khai VPS 24/7 |
| **[research/quant_audit_2026_12/](research/quant_audit_2026_12/)** | Toàn bộ script backtest & audit (`KC4H`, `TSMOM`, `OFI`, `Reversal`, `Lead-Lag`, `research_100usd*.py`, `report_*.py`) |

---

## 📦 CÀI ĐẶT & CHẠY THỬ

### 1. Bộ cài Desktop Windows (`v2.9.8`)
- **Windows NSIS Installer:** `release/telegram-binance-signal-executor_2.9.8_x64-setup.exe` (build từ Tauri + PyInstaller sidecar).

### 2. Chạy Backend / Linux VPS
```bash
git clone https://github.com/DungDT293/bottradecrypto.git
cd bottradecrypto
pip install -r requirements.txt
cp .env.example .env   # Điền BINANCE_LIVE_API_KEY, TELEGRAM_BOT_TOKEN, GEMINI_API_KEY
python backend/launcher.py
```

### 3. Kiểm thử (`pytest`)
```powershell
pytest tests/test_telegram_ai_upgrades.py tests/test_market_sentiment_news_guardian.py tests/test_market_regime_shield.py -q
```
*(Đã xác minh `19 passed` cho cụm test `v2.9.8` News Guardian + Regime Shield + Telegram upgrades).*
