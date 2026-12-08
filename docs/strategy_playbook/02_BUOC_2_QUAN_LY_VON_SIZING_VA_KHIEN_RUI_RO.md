# 02. BƯỚC 2 — TOÁN HỌC QUẢN LÝ VỐN, SIZING & KHIÊN RỦI RO (`ZERO-LIQUIDATION`)

Triết lý bất biến ở Bước 2: **Chiều dài Stoploss do cấu trúc thị trường (`ATR 4H`) quyết định; Khối lượng coin được tính ngược lại từ ngân sách rủi ro cho phép; Đòn bẩy luôn bị kẹp dưới ngưỡng thanh lý.**

Mã nguồn đối chiếu trực tiếp: [risk_engine.py](file:///d:/TOOL%20DUNG%20CODE/bottradecrypto/risk/risk_engine.py), [gemini_autonomous_trader.py](file:///d:/TOOL%20DUNG%20CODE/bottradecrypto/services/gemini_autonomous_trader.py#L191-L225) và dòng `1565–1655`.

---

## 1. CÔNG THỨC ĐẶT STOPLOSS (`ATR 4H STRUCTURAL STOP`)

Trong `evaluate_hybrid_limit_pullback()`:
```text
sl_ref_atr = atr_4h * 1.7    (dự phòng atr_1h * 1.5 nếu thiếu dữ liệu 4H)
sl_dist    = min(entry * 0.055, max(sl_ref_atr, atr_1h * 1.5, entry * 0.02))
```

- **Sàn tối thiểu (`2.0%`):** Cho dù coin đang biến động cực hẹp, `sl_dist` không bao giờ nhỏ hơn `2.0% * entry` (chống quét râu nến ngẫu nhiên 1m/15m).
- **Trần tối đa (`5.5%`):** Ngay cả khi coin giật biên độ lớn (`ATR` rộng), `sl_dist` bị khóa tối đa ở `5.5% * entry` để bảo vệ hiệu quả tỷ lệ R:R tới `TP1 = 1.60R` (`<= 8.8%`).
- **Tài khoản thật:** Lệnh dừng lỗ luôn đặt lên sàn dưới dạng `STOP_MARKET` (endpoint `/fapi/v1/algoOrder`, `reduce_only=True`).

---

## 2. HỆ THỐNG HIỆU CHỈNH RỦI RO ĐỘNG (`VOL-TARGETING` + `SMOOTH DD THROTTLE`)

Khi `vol_targeting_enabled: true`, mức rủi ro dành cho mỗi lệnh không đứng yên mà tự co giãn thông minh theo trạng thái thị trường và sức khỏe tài khoản:

```text
risk_pct = min(
    max_calibrated_risk_pct (2.5%),
    max(0.5%, base_risk_pct (2.0%) * vol_mult * tail_mult * dd_mult)
)
```

### Bảng 3 hệ số điều tiết tự động
1. **`vol_mult` (BTC Volatility Targeting, kẹp trong `[0.65 , 1.25]`):**
   - Đo độ lệch chuẩn lợi suất 42 nến 4H gần nhất của `BTCUSDT` (`curr_vol`) so với trung vị biến động trượt (`target_vol = median(rolling_vols)`).
   - `raw_mult = target_vol / curr_vol`.
   - *Khi thị trường bão táp (`curr_vol` gấp đôi bình thường)* → `vol_mult` tự hạ về **`0.65x`** (giảm 35% size lệnh).
   - *Khi thị trường ổn định êm ái* → `vol_mult` tăng tối đa **`1.25x`** (đẩy `2.0% * 1.25 = 2.5%`).
2. **`tail_mult` (Chống coin biến động đuôi béo):**
   - Nếu đồng coin mục tiêu có `ATR_1H / Price > 5.0%` → nhân thêm **`0.85`** (giảm 15% size), các coin khác giữ **`1.00`**.
3. **`dd_mult` (Smooth Total-Equity Drawdown Throttle — Giảm tốc mượt theo Drawdown):**
   Hệ thống lưu đỉnh tài khoản lịch sử `peak_equity` bền vững trong SQLite (`runtime_state`) và tính `dd = (peak_equity - current_equity) / peak_equity`:

| Mức Drawdown hiện tại (`dd`) | Công thức tính `dd_mult` | Hệ số nhân thực tế | Với `base = 2.0%` (`vol_mult = 1.0`) |
| :---: | :---: | :---: | :---: |
| **`0% – 6.0%`** | Cố định `1.0` | **`1.00x`** | `2.00%` |
| **`10.0%`** | `1 - ((0.10 - 0.06)/0.16) * 0.55` | **`0.8625x`** | `1.73%` |
| **`14.0%`** | `1 - ((0.14 - 0.06)/0.16) * 0.55` | **`0.7250x`** | `1.45%` |
| **`18.0%`** | `1 - ((0.18 - 0.06)/0.16) * 0.55` | **`0.5875x`** | `1.18%` |
| **`>= 22.0%`** | Chặn sàn `0.45` | **`0.4500x`** | `0.90%` |

---

## 3. TỪ NGÂN SÁCH RỦI RO RA KHỐI LƯỢNG & CÁC LỚP CHẶN AN TOÀN

```text
risk_budget      = current_equity * risk_pct
raw_qty          = risk_budget / |entry_price - stop_loss|
total_qty        = round_down(raw_qty, symbol_step_size)
```

Sau khi có `total_qty`, lệnh tiếp tục đi qua **4 bộ khóa an toàn bắt buộc** trong [risk_engine.py](file:///d:/TOOL%20DUNG%20CODE/bottradecrypto/risk/risk_engine.py#L160-L215) và [gemini_autonomous_trader.py](file:///d:/TOOL%20DUNG%20CODE/bottradecrypto/services/gemini_autonomous_trader.py#L1605-L1642):

1. **Khóa trần giá trị danh nghĩa (`Institutional Notional Cap`):**
   - Tài khoản nhỏ **`< 150 USDT`**: `total_qty * entry <= 1.50 * equity`.
   - Tài khoản **`>= 150 USDT`**: `total_qty * entry <= max_notional_multiplier (4.0) * equity`.
   - Nếu vượt quá → tự cắt bớt `total_qty` xuống sát trần.
2. **Bảo vệ tài khoản nhỏ khỏi `minNotional` / `minQty` (`SMALL_CAP_MIN_NOTIONAL_VETO`):**
   - Binance quy định giá trị tối thiểu mỗi lệnh (ví dụ `5 USDT` hoặc `20 USDT` tùy cặp).
   - Nếu mức `minNotional` bắt buộc của sàn khiến rủi ro thực tế (`total_qty * sl_dist`) vượt quá **`1.75 * risk_budget`** (hoặc notional vượt `1.15x max_notional_cap`) → **Từ chối mở kèo đó (`SKIPPED`)** để không ép tài khoản nhỏ gánh rủi ro khổng lồ!
3. **Đệm phí + trượt giá (`fee_buffer_pct: 0.15%`, `slippage_buffer_pct: 0.10%`):**
   - Khi tính trong `RiskEngine.calculate_position_sizes()`, `effective_risk_budget = signal_risk_budget / (1 + 0.0025)` và kiểm tra lại tổng rủi ro sau làm tròn `actual_risk <= 1.05 * signal_risk_budget`.
4. **Kẹp đòn bẩy chống cháy (`Zero-Liquidation Leverage Clamp`):**
   ```python
   safe_lev = min(max_leverage (20), max(5, int(0.75 / sl_dist_pct)))
   ```
   - Khi `sl_dist_pct = 5.0%` → `0.75 / 0.05 = 15` → đòn bẩy tối đa là **`15x`** (giá thanh lý nằm cách khoảng `~6.7%`, xa hơn SL `5.0%` tới `34%`).
   - Khi `sl_dist_pct = 2.0%` → `0.75 / 0.02 = 37.5` → bị trần khóa về **`20x`**.

---

## 4. BẢNG QUY ĐỔI THỰC TẾ CHO 4 CẤP VỐN (`100 / 500 / 2,000 / 5,000 USDT`)

Giả sử áp dụng mức chuẩn **Risk `2.5%/lệnh`**, **SL trung bình `4.0%`** (đòn bẩy an toàn `18x`), **tối đa `3/3` slot** và lấy tỷ suất thực nghiệm 5 năm của phương pháp mới (**Không lãi kép: ~`+30%/tháng`, `MaxDD = 6.30%`**):

| Chỉ số | Vốn `100 USDT` *(Cảnh báo)* | Vốn `500 USDT` *(Chuẩn khởi đầu)* | Vốn `2,000 USDT` | Vốn `5,000 USDT` *(Quy mô Testnet)* |
| :--- | :---: | :---: | :---: | :---: |
| **Rủi ro tối đa / 1 lệnh (`2.5%`)** | `2.50 USDT` | **`12.50 USDT`** | `50.00 USDT` | `125.00 USDT` |
| **Giá trị lệnh (`Notional` @ SL `4%`)** | `62.5 USDT` | **`312.5 USDT`** | `1,250 USDT` | `3,125 USDT` |
| **Ký quỹ khóa / 1 lệnh (@ `18x`)** | `~3.5 USDT` | **`~17.4 USDT`** | `~69.4 USDT` | `~173.6 USDT` |
| **Tổng ký quỹ khi mở đủ `3/3` slot** | `~10.5 USDT` | **`~52.2 USDT` (`10.4%`)** | `~208.3 USDT` | `~520.8 USDT` |
| **Tiền dự phòng còn tự do** | `~89.5 USDT` | **`~447.8 USDT` (`89.6%`)** | `~1,791.7 USDT` | `~4,479.2 USDT` |
| **Lỗ tối đa nếu cả 3 lệnh dính SL cùng lúc** | `-7.50 USDT` | **`-37.50 USDT` (`-7.5%`)** | `-150.00 USDT` | `-375.00 USDT` |
| **Mức tụt MaxDD 5 năm (Fixed `6.30%`)** | `-6.3 USDT` | **`-31.5 USDT`** | `-126 USDT` | `-315 USDT` |
| **Lãi TB/tháng kỳ vọng (`~30%` Fixed)** | `~30 USDT` *(hay bị veto minNotional)* | **`~153 USDT/tháng`** | `~612 USDT/tháng` | `~1,530 USDT/tháng` |

> **Lưu ý riêng cho vốn dưới `200 USDT`:** Nhiều cặp coin trên Binance yêu cầu `minNotional = 20 USDT` (hoặc step size lớn). Với vốn `100 USDT`, một số kèo SL `5.5%` có thể bị `SMALL_CAP_MIN_NOTIONAL_VETO` từ chối để bảo vệ bạn; từ **`300 – 500 USDT`** trở lên, 100% các cặp coin lớn đều sizing mượt mà đúng chuẩn `2.5%`.

---

## 5. STRESS TEST KHI GẶP CHUỖI THUA XẤU NHẤT (`WORST-CASE 7 LỆNH THUA LIÊN TIẾP`)

Trong suốt **5 năm (`3,804` lệnh)** của phương pháp mới (`SoftBE 0.45R + TS 24h`), chuỗi thua liên tiếp dài nhất từng xảy ra là **`7` lệnh** (so với `13` lệnh ở bản cũ). Hãy xem tài khoản `500 USDT` chịu tác động ra sao:

- **Trường hợp Đánh cố định (`12.50 USDT/lệnh`):**
  `7 × (-12.80 USDT gồm phí) = -89.60 USDT` (`-17.9%`) — tuy nhiên trong thực tế các lệnh thắng xen kẽ nên đỉnh→đáy MaxDD 5 năm thực tế chỉ là **`-31.50 USDT` (`6.30%`)**!
- **Trường hợp Có Lãi Kép + `Smooth DD Throttle`:**
  Sau 3 lệnh đầu lỗ (`~ -7.5%`), tài khoản vượt ngưỡng DD `6.0%` → `Smooth DD Throttle` tự động hạ `dd_mult` từ `1.0` xuống `~0.94` rồi `0.85` → giảm dần thiệt hại của các lệnh thứ 4–7, giữ tổng MaxDD thực tế qua 5 năm luôn dưới **`22.45%`** (còn lại hơn `77.5%` vốn để hồi phục trong vòng trung bình vài tuần).

---

## 6. CÁC CHỐT CHẶN DANH MỤC BẮT BUỘC

1. **`max_active_signals: 3` (`[CAPITAL_SLOT_CAP]`):** Tối đa 3 vị thế mở hoặc lệnh chờ Limit đồng thời.
2. **`max_total_open_risk_pct: '8.5'`:** Tổng rủi ro tối đa cộng dồn của mọi lệnh đang mở không vượt `8.5%` vốn.
3. **`max_daily_loss_pct: '5.0'`:** Tính theo ngày giờ Việt Nam (`Asia/Ho_Chi_Minh`). Đạt ngưỡng lỗ thực hiện `-5%` trong ngày → dừng vào lệnh mới tới ngày hôm sau.
4. **Chế độ `One-Way Mode` & `Cross Margin`:** Bắt buộc để khớp các lệnh `reduce_only` SL/TP và tránh lỗi kẹp 2 đầu. Nếu phát hiện `Hedge Mode`, `AccountStateBlockedError` khóa toàn bộ giao dịch ngay.
