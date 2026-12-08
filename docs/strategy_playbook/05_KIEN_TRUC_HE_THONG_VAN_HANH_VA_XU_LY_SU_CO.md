# 05. KIẾN TRÚC VẬN HÀNH 24/7, CẤU HÌNH CHUẨN & QUY TRÌNH KIỂM SOÁT LIVE

Tài liệu kỹ thuật hướng dẫn giữ bot + giao diện Desktop chạy bền bỉ **24/7 trên Windows**, đồng bộ cấu hình không sai lệch, kiểm tra định kỳ và xử lý sự cố tức thời.

---

## 1. KIẾN TRÚC CHỐNG MẤT KẾT NỐI (`WATCHDOG ↔ TAURI ↔ FASTAPI ↔ SQLITE`)

```mermaid
flowchart LR
    TASK["Windows Task: BotTradeCrypto_24x7"] --> WD["watchdog_24_7.ps1 (Kiểm tra mỗi 30s)"]
    WD -->|"Giữ sống Port 8765"| PY["Backend Python (python -m backend.launcher)"]
    PY -->|"Ghi READY + Token"| HS["%APPDATA%/.../backend_handshake.json"]
    APP["Desktop app.exe (Tauri v2)"] -->|"1. Probe TCP /api/health"| HS
    HS -->|"Healthy -> Attach thẳng Port 8765"| PY
    APP -->|"2. Không có Watchdog -> Spawn sidecar"| SC["backend.exe (Port động, 45s timeout)"]
    UI["React UI (api.ts + AppContext.tsx)"] -->|"Timeout 12s + Auto Retry 401"| PY
    PY -->|"Non-blocking /snapshot + Weight Guard"| BN["Binance USD-M Futures API"]
    PY -->|"Single-instance Polling (No 409)"| TG["Telegram Bot & Telethon"]
```

### Cơ chế bảo vệ ổn định đã tích hợp (`v2.9.6`)
1. **Tauri tự gắn vào Watchdog (`lib.rs`):**
   - Hàm `is_backend_healthy()` mở kết nối TCP loopback tới cổng trong `backend_handshake.json` và đọc vòng lặp đầy đủ cả HTTP header lẫn JSON body (`200` + `"status"`).
   - Nếu Watchdog `python.exe` đã chạy sẵn trên cổng `8765`, `app.exe` **gắn trực tiếp** (không xóa handshake, không spawn thêm `backend.exe`, loại bỏ trùng Binance API Weight `2022/2400` và lỗi Telegram `409 Conflict`).
   - Khi đóng cửa sổ `app.exe`, chỉ tắt `backend.exe` nếu `app.exe` là bên tự spawn (`owned_child == true`), không đụng tới tiến trình Watchdog 24/7.
2. **Tự hồi phục khi backend restart (`recovery_lock` + `api.ts`):**
   - Mỗi lần gọi `get_backend_info()`, Tauri kiểm tra lại cổng đang lưu; nếu backend cũ đã restart, tự đọc `backend_handshake.json` mới nhất hoặc spawn lại sidecar dưới khóa `recovery_lock`.
   - Frontend (`api.ts`) có `fetchWithTimeout` (`12,000ms`), tự xóa cache handshake và retry 1 lần khi gặp `401` hoặc lỗi mạng tạm thời; `AppContext.tsx` đối chiếu thêm `/api/health` trước khi bật cảnh báo mất kết nối.
3. **`/api/snapshot` không nghẽn (`router.py`):**
   - Đồng bộ lịch sử `stats_svc.sync_binance_income(days_back=30)` được đẩy sang tác vụ nền bất đồng bộ `_bg_income_sync()` với timeout `15s` và single-flight guard; `sync_account(force=False)` dùng timeout `5s` rơi về cache nếu sàn nghẽn.

---

## 2. DANH MỤC FILE BACKUP & ĐỒNG BỘ KHI CHUYỂN MÁY / VPS

| File / Thư mục | Chức năng | Quy tắc đồng bộ |
| :--- | :--- | :--- |
| [config.yaml](file:///d:/TOOL%20DUNG%20CODE/bottradecrypto/config.yaml) | Toàn bộ thông số chiến lược, risk, watchlist | Sau khi sửa ở gốc repo, **bắt buộc copy đồng bộ** sang `%APPDATA%\telegram_binance_signal_executor\config.yaml` và `%LOCALAPPDATA%\telegram-binance-signal-executor\config.yaml` |
| `.env` | Binance Key/Secret (Live & Testnet), Telegram API | Giữ tuyệt mật; không chia sẻ hoặc đưa lên Git |
| `data/trading_state.db` | Bảng `signals`, `orders`, `signal_timeline`, `runtime_state.peak_equity` | Backup định kỳ mỗi tuần; Watchdog đọc/ghi tại `./data` |
| `data/telegram_user.session` | Phiên Telethon đã đăng nhập | Backup cùng DB để chuyển máy không cần xác thực lại OTP |
| `logs/watchdog.log` & `logs/bot_24x7.log` | Nhật ký Watchdog, Market Regime, lệnh SL/TP/SoftBE/TimeStop | Đọc khi cần kiểm toán hoặc debug |

---

## 3. BỘ CẤU HÌNH CHUẨN `config.yaml` (CHÚ THÍCH TỪNG THÔNG SỐ)

```yaml
ai:
  enabled: true                     # Bật bộ quét tự động AI Quant
  min_confidence: 80                # Ngưỡng điểm tự tin tối thiểu (Hybrid trả 86..94)
  scan_interval_minutes: 5          # Quét rổ 27 coin mỗi 5 phút
execution:
  ai_donchian_entry_ttl_seconds: 43200  # Hạn lệnh chờ Donchian Limit: 12 giờ
  ai_pullback_entry_ttl_seconds: 36000  # Hạn lệnh chờ Hybrid Limit: 10 giờ
  breakeven_offset_pct: '0.15'          # Đệm hòa vốn +0.15% bù phí Maker/Taker
  breakeven_trigger_tp_index: 1         # Kích hoạt BE mặc định khi chạm TP1
  champ_allow_btc_trade: false          # Khóa đánh trực tiếp BTC (5Y chứng minh BTC âm -9.98$)
  donchian_breakout_enabled: true       # Bật nhánh Donchian 20 4H bổ trợ
  donchian_max_slots: 2                 # Tối đa 2/3 slot cho Donchian
  early_invalidation_cut_enabled: false # Tắt cắt sớm theo nến 15m/1H (tránh cắt non swing 4H)
  emergency_shock_defense_enabled: true # Phòng vệ khi BTC sốc mạnh
  hybrid_use_2h_trigger: true           # Dùng EMA/RSI 2H + cổng 1D EMA200 kích hoạt Pullback
  macro_event_guard_enabled: true       # Né giờ tin kinh tế lớn (CPI/FOMC/NFP)
  macro_event_post_minutes: 15          # Nghỉ thêm 15 phút sau giờ tin
  macro_event_pre_minutes: 20           # Nghỉ trước 20 phút khi sắp có tin
  max_calibrated_risk_pct: 2.5          # Trần rủi ro tối đa/lệnh (2.5%)
  min_rr_tp1: '1.50'                    # Tỷ lệ R:R tối thiểu tới TP1
  multi_tp_default_weight_mode: FIXED_35_35_30  # Chia chốt 35% TP1 / 35% TP2 / 30% TP3
  shock_defense_keep_sl_positions: true # Giữ vị thế đã có SL cứng khi hủy lệnh chờ
  smooth_dd_throttle_enabled: true      # Giảm size mượt từ 1.0x -> 0.45x khi DD 6%..22%
  soft_be_enabled: true                 # BẬT giáp Soft Breakeven trước TP1
  soft_be_r_multiple: '0.45'            # Kéo SL về hòa vốn khi lãi đạt +0.45R
  soft_oi_bonus_enabled: true           # Cộng điểm mềm từ Open Interest
  stale_position_timeout_hours: 24.0    # BẬT Time-Stop: đóng lệnh nếu quá 24h chưa chạm TP1
  strict_be_after_tp1_only: true        # Vẫn khóa các tier sớm trước TP1 ngoài SoftBE
  tp1_target_weight_pct: '35.0'         # Chốt 35% tại TP1
  vol_target_max_mult: 1.25             # Hệ số tối đa khi biến động BTC thấp
  vol_target_min_mult: 0.65             # Hệ số tối thiểu khi biến động BTC cao
  vol_targeting_enabled: true           # Bật điều tiết quy mô theo biến động BTC 4H
  volatility_halt_cooldown_seconds: 14400 # Đóng băng 4 giờ nếu BTC giật >= 4.5 sigma
  volatility_halt_sigma: 4.5            # Ngưỡng Z-Score 1H BTC kích hoạt đóng băng
risk:
  breakeven_after_tp1_default: true     # Cho phép reconciliation quản lý BE/Trailing
  margin_mode: CROSSED                  # Dùng Cross Margin + kẹp đòn bẩy Zero-Liq
  max_active_signals: 3                 # Trần cứng tối đa 3 vị thế mở đồng thời
  max_daily_loss_pct: '5.0'             # Chạm -5% vốn trong ngày -> khóa vào thêm lệnh
  max_leverage: 20                      # Trần đòn bẩy tuyệt đối 20x
  max_margin_per_trade_pct: '15.0'      # Ký quỹ tối đa mỗi lệnh không vượt 15% vốn
  max_notional_multiplier: '4.0'        # Giá trị vị thế không vượt 4x vốn
  max_total_open_risk_pct: '8.5'        # Tổng rủi ro 3 lệnh mở tối đa 8.5% vốn
  risk_per_signal_pct: '2.0'            # Mức rủi ro nền tảng trước Vol-Targeting
```

---

## 4. QUY TRÌNH KIỂM SOÁT HÀNG NGÀY, HÀNG TUẦN & HÀNG THÁNG (SOP)

### 4.1. Kiểm tra nhanh trạng thái sống (30 giây mỗi sáng)
```powershell
$hs = Get-Content "$env:APPDATA\telegram_binance_signal_executor\backend_handshake.json" | ConvertFrom-Json
$h = Invoke-RestMethod "http://$($hs.host):$($hs.port)/api/health"
$s = Invoke-RestMethod "http://$($hs.host):$($hs.port)/api/snapshot" -Headers @{"X-Session-Token"=$hs.session_token}
Write-Host "Status=$($h.status) | Uptime=$($h.uptime_seconds)s | Mode=$($s.mode) | Positions=$($s.positions.Count)/3 | Orders=$($s.orders.Count)"
```
- Xác nhận đúng `1` backend đang chạy (`python.exe` của Watchdog trên Port `8765`, hoặc `backend.exe` nếu chạy app độc lập).
- Xác nhận `orders.Count` luôn tương ứng đủ SL + TP cho từng vị thế mở (ví dụ `3` vị thế = `12` lệnh: `3 SL Algo` + `9 TP Limit`).

### 4.2. Kiểm toán cuối tuần & cuối tháng (Live vs Backtest Audit)
Mỗi cuối tháng đối chiếu lịch sử giao dịch thực tế với chuẩn 5 năm:
- **Tỷ lệ thoát `SOFT_BE` vs `FULL_SL`:** Trong backtest 5Y, `SOFT_BE` chiếm `~44%` và `FULL_SL` chỉ `~13%`. Nếu `SOFT_BE` vượt quá `65%` trong một thị trường siêu giật râu, có thể nâng nhẹ `soft_be_r_multiple` từ `'0.45'` lên `'0.48'`.
- **Trượt giá `TIME_STOP_24H`:** Kiểm tra chênh lệch giữa giá đóng Market thực tế và giá đóng nến giờ thứ 24 trên sàn.
- **Kiểm tra unit tests sau bất kỳ chỉnh sửa nào:** Chạy `pytest -q` (phải pass toàn bộ `345 passed`).

---

## 5. BẢNG XỬ LÝ 8 SỰ CỐ THỰC TẾ THƯỜNG GẶP

| Sự cố | Nguyên nhân gốc | Hành động xử lý ngay |
| :--- | :--- | :--- |
| **App báo "Mất kết nối Backend"** | Backend vừa restart/đổi cổng hoặc chạy lệch bản cũ | Mở `app.exe` bản mới (`v2.9.6` đã tự dò handshake & retry `401`); kiểm tra `watchdog.log` |
| **Telegram báo lỗi `409 Conflict`** | Có `>= 2` tiến trình cùng chạy 1 Telegram Bot Token | Tắt tiến trình thừa trong Task Manager (chỉ giữ 1 `python.exe` Watchdog hoặc 1 `backend.exe`) |
| **`[BINANCE WEIGHT GUARD]` 1800+/2400** | Chạy trùng 2 backend hoặc quét quá nhiều request đồng thời | Kiểm tra chỉ chạy 1 backend duy nhất |
| **Không thấy vào lệnh dù đang mở App** | Đã đủ `3/3` slot (`[CAPITAL_SLOT_CAP]`) hoặc đang `VOLATILITY_HALT` / `CHOPPY` | Đọc `logs/bot_24x7.log` để thấy lý do lọc chính xác — tuyệt đối không tắt bộ lọc ép vào |
| **Sửa `config.yaml` xong không thấy đổi** | App đọc bản ở `%APPDATA%`, Watchdog đọc bản ở gốc repo | Copy đè `config.yaml` vào cả `%APPDATA%` và `%LOCALAPPDATA%` rồi khởi động lại backend |
| **Lệnh `LIMIT` biến mất sau vài tiếng** | Quá `TTL 10h` chưa khớp hoặc bị từ chối `-5022 POST_ONLY` | Bình thường theo thiết kế chống mua đuổi / chống kèo hết hạn |
| **Lệnh đóng đột ngột sau 24 giờ** | Kích hoạt `Time-Stop 24h` vì chưa chạm `TP1` | Bình thường theo thiết kế; kiểm tra Telegram hoặc bảng `alerts` |
| **Build lại exe sau khi sửa code Python/React** | Chạy `backend.exe` cũ vẫn giữ code cũ | Chạy `pytest -q`, sau đó `pyinstaller --noconfirm backend-x86_64-pc-windows-msvc.spec` (và `npm.cmd run build` + `cargo build --release` nếu sửa UI/Rust) |
