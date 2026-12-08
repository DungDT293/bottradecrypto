# 03. BƯỚC 3 — CƠ CHẾ THOÁT LỆNH (`35/35/30` + `SOFT BE 0.45R` + `TIME-STOP 24H` + `TRAILING`)

Bước 3 chính là **trái tim tạo nên sự khác biệt giữa một hệ thống trung bình (`WinRate 46.7%`, `MaxDD 26.25%`) và phương pháp đột phá (`WinRate 77.8%`, `PF 2.15`, `MaxDD 6.30%`)**.

Mã nguồn đối chiếu trực tiếp: [reconciliation.py](file:///d:/TOOL%20DUNG%20CODE/bottradecrypto/execution/reconciliation.py#L707-L1115), [order_manager.py](file:///d:/TOOL%20DUNG%20CODE/bottradecrypto/execution/order_manager.py#L405-L490) và [trailing_tp_manager.py](file:///d:/TOOL%20DUNG%20CODE/bottradecrypto/execution/trailing_tp_manager.py).

---

## 1. SƠ ĐỒ VÒNG ĐỜI HOÀN CHỈNH CỦA MỘT VỊ THẾ (`STATE MACHINE`)

```mermaid
stateDiagram-v2
    [*] --> ENTRY_PENDING: Đặt Limit Post-Only GTX
    ENTRY_PENDING --> CANCELED: Quá 10h chưa khớp (TTL)
    ENTRY_PENDING --> OPEN_PROTECTED: Khớp lệnh -> Gắn 1 SL Algo + 3 TP Limit
    OPEN_PROTECTED --> BREAKEVEN_SL_ACTIVATED: Đạt +0.45R (Soft BE) hoặc chạm TP1
    OPEN_PROTECTED --> TIME_STOP_CLOSED: Tuổi lệnh >= 24h & chưa khớp TP1
    OPEN_PROTECTED --> SL_CLOSED: Chạm SL gốc (-1.0R)
    BREAKEVEN_SL_ACTIVATED --> BE_CLOSED: Quay về chạm SL hòa vốn (+0.15% đệm phí)
    BREAKEVEN_SL_ACTIVATED --> TIME_STOP_CLOSED: Tuổi lệnh >= 24h & vẫn chưa khớp TP1
    BREAKEVEN_SL_ACTIVATED --> TP1_FILLED: Chạm TP1 (chốt 35% @ 1.60R)
    TP1_FILLED --> TIER_A_LOCKED: Đạt +1.2% / +2% / +3% / +6% / +10% giá
    TP1_FILLED --> TP2_FILLED: Chạm TP2 (chốt 35% @ 2.80R)
    TIER_A_LOCKED --> TP2_FILLED: Chạm TP2 (35%) -> Dời SL lên giá TP1
    TP2_FILLED --> MOONBAG_TRAILING: Trailing 30% còn lại (2.0% - 4.5% ATR)
    MOONBAG_TRAILING --> TP3_OR_TRAIL_CLOSED: Chạm TP3 (4.50R) hoặc quét Trailing SL
```

---

## 2. PHÂN BỔ CHỐT LỜI `35 / 35 / 30` (`FIXED_35_35_30`)

Ngay khi phát hiện vị thế vừa khớp (`actual_amt > 0`), bot đặt đồng bộ **1 lệnh SL Algo (`STOP_MARKET`)** và **3 lệnh TP Limit (`reduce_only = True`)**:

| Tầng TP | Bội số R | Tỷ trọng chốt | Lợi nhuận trên `12.50 USDT` risk (vốn `500 USDT`) | Vai trò |
| :--- | :---: | :---: | :---: | :--- |
| **TP1** | **`1.60R`** | **`35%`** | `+7.00 USDT` | Chốt một phần lớn, vô hiệu hóa Time-Stop 24h |
| **TP2** | **`2.80R`** | **`35%`** | `+12.25 USDT` | Thu lãi cốt lõi; đồng thời dời SL lên đúng mức TP1 |
| **TP3** | **`4.50R`** | **`30%`** *(Moonbag)* | `+16.88 USDT` | Gồng ăn trọn siêu sóng (hoặc thoát bằng Trailing) |
| **Tổng cộng** | — | **`100%`** | **`+36.13 USDT` (`+2.89R`)** | Trừ phí sàn 2 chiều còn ròng thực tế **`~+35.83 USDT`** |

*Quy tắc Anti-Dust (chống kẹt coin lẻ):* Khối lượng của TP1 và TP2 được làm tròn xuống theo `step_size` (`35%`), còn **TP3 luôn nhận toàn bộ phần dư (`total_qty - tp1_qty - tp2_qty`)**, đảm bảo đóng hết là sạch tài khoản về `0.000`.

---

## 3. VŨ KHÍ SỐ 1 — `SOFT BREAKEVEN @ 0.45R`

Được thực thi tự động trong [reconciliation.py](file:///d:/TOOL%20DUNG%20CODE/bottradecrypto/execution/reconciliation.py#L770-L870) (`soft_be_enabled: true`, `soft_be_r_multiple: '0.45'`).

### 3.1. Công thức điều kiện & Khiên `-2021`
Trên mỗi vòng đối soát khi vị thế chưa đạt hòa vốn (`not is_at_least_be`):
1. Lấy giá SL tham chiếu `ref_sl_px` từ lệnh Algo SL đang mở (hoặc cột `stop_loss` / `sl_price` trong bảng `signals`).
2. Tính `sl_dist = |entry_p - ref_sl_px|` (`1R`) và khoảng di chuyển thuận lợi `fav_move = (mark_p - entry_p)` *(hoặc `entry_p - mark_p` nếu SHORT)*.
3. **`current_r_mult = fav_move / sl_dist`**.
4. **Điều kiện kích hoạt Soft BE:**
   - `current_r_mult >= Decimal("0.45")`; **VÀ**
   - `mark_p` đã thoát khỏi Entry tối thiểu **`±0.30%`** (`1.003` cho LONG, `0.997` cho SHORT).
5. **Tính giá SL Hòa Vốn (`be_price`):**
   - **LONG:** `entry_p * 1.0015` (cộng `0.15%` để dư bù phí vào + ra).
   - **SHORT:** `entry_p * 0.9985` (trừ `0.15%`).
6. **Khiên chống lỗi Binance `-2021` ([order_manager.py](file:///d:/TOOL%20DUNG%20CODE/bottradecrypto/execution/order_manager.py#L434-L445)):**
   - Binance từ chối nếu SL đặt sát `mark_price` (`-2021 Order would immediately trigger`). Bot chỉ dời SL khi `be_price` còn cách `current_mark` ít nhất **`0.40%`** (`be_price < mark * 0.996` cho LONG, `be_price > mark * 1.004` cho SHORT).
   - Vì `sl_dist >= 2.0%`, tại ngưỡng `0.45R` giá đã chạy tối thiểu `0.90%` (`>> 0.55%` cần thiết), luôn thỏa điều kiện `-2021` rất an toàn.

### 3.2. Thứ tự hoán đổi SL "Đặt Mới Trước — Hủy Cũ Sau"
1. **Đặt Algo SL Hòa Vốn mới (`be_...`) lên Binance trước** và chờ sàn xác nhận `exchange_order_id`.
2. Nếu đặt SL mới thành công, hủy các lệnh entry chờ khớp còn sót của signal đó.
3. Cuối cùng mới **hủy lệnh SL gốc cũ**. Nếu bước 1 thất bại vì mạng/API, SL gốc cũ **vẫn nguyên vẹn 100%**.

---

## 4. VŨ KHÍ SỐ 2 — `STALE POSITION TIME-STOP @ 24H`

Được thực thi tại bước 8 trong [reconciliation.py](file:///d:/TOOL%20DUNG%20CODE/bottradecrypto/execution/reconciliation.py#L1090-L1110) (`stale_position_timeout_hours: 24.0`).

- **Điều kiện kích hoạt:** `pos_age_hours >= 24.0` **VÀ** `tp1_filled == False` (chưa từng khớp chốt 35% đầu tiên).
- **Quy trình đóng 6 bước (`_execute_early_invalidation_close`):**
  1. Hủy toàn bộ lệnh `TP LIMIT` đang treo của symbol (`cancel_all_orders`) để mở hạn mức `reduce_only`.
  2. Làm tròn khối lượng hiện tại theo `step_size`.
  3. Gửi lệnh **`MARKET` `reduce_only=True`** đóng sạch vị thế ngay lập tức.
  4. Sau khi khớp đóng vị thế thành công, hủy lệnh `SL Algo` còn treo trên sàn.
  5. Cập nhật SQLite: đánh dấu signal `CLOSED`, ghi log `TIME_STOP`, hủy order trong DB.
  6. Bắn thông báo Telegram + `AlertService` và giải phóng `1 slot` ngay cho vòng quét tiếp theo.

*Lưu ý quan trọng:* Nếu trước mốc 24h vị thế **đã chạm `TP1` (`tp1_filled == True`)**, Time-Stop **tự động nhả** để phần 65% còn lại (lúc này đã khóa lãi chắc chắn) tiếp tục gồng sang TP2/TP3 trong nhiều ngày nếu xu hướng lớn vẫn tiếp diễn!

---

## 5. KHÓA LÃI BẬC THANG (`TIER A`, `TIER B`) & TRAILING MOONBAG `30%` (`TIER C`)

Khi `is_at_least_be == True` hoặc `tp1_filled == True`, biến `allow_early_tiers` mở khóa 3 cơ chế bảo vệ lãi nâng cao trong [reconciliation.py](file:///d:/TOOL%20DUNG%20CODE/bottradecrypto/execution/reconciliation.py#L871-L975):

### 5.1. Tier A — 5 bậc Khóa lãi tự động theo `% giá chạy`
*(Chỉ dời tiến lên bậc cao hơn, áp dụng cho non-Donchian setups)*

| Khi giá chạy thuận lợi đạt | Bot tự dời SL lên khóa chặt tối thiểu |
| :---: | :---: |
| **`>= +1.2%`** (`trail_p1_2`) | **`+0.8%`** trên Entry |
| **`>= +2.0%`** (`trail_p2`) | **`+1.4%`** trên Entry |
| **`>= +3.0%`** (`trail_p3`) | **`+2.2%`** trên Entry |
| **`>= +6.0%`** (`trail_p6`) | **`+3.2%`** trên Entry |
| **`>= +10.0%`** (`trail_p10`) | **`+6.0%`** trên Entry |

### 5.2. Tier B — Khớp `TP2 (2.80R)` → Dời SL về thẳng `TP1 (1.60R)`
Khi TP2 đã khớp (hoặc giá chạm TP2), `target_trail_px` được nâng lên ít nhất bằng mức **`tp1_price`** (`trail_tp1`), đảm bảo 30% Moonbag cuối cùng tệ nhất cũng thoát ở mức lãi `1.60R`!

### 5.3. Tier C — Trailing Moonbag `30%` ([trailing_tp_manager.py](file:///d:/TOOL%20DUNG%20CODE/bottradecrypto/execution/trailing_tp_manager.py))
- Kích hoạt sau TP1 + TP2 (khi giá đi thêm `>= 2.0%`), bám sau đỉnh cao nhất (LONG) hoặc đáy thấp nhất (SHORT) một khoảng cách động theo ATR, kẹp trong **`[2.0% , 4.5%]`** (mặc định `2.5%` – `2.8%`).
- Bất biến: SL mới chỉ được ghi đè nếu **chặt hơn (lãi cao hơn)** SL hiện tại (`trail_price > current_sl` cho LONG, `<` cho SHORT).

---

## 6. BỐN KỊCH BẢN MINH HỌA CHI TIẾT TỪNG GIỜ (VỐN `500 USDT`, RISK `12.50 USDT`)

| Kịch bản | Diễn biến theo thời gian | Kết quả cuối cùng trên tài khoản | Tỷ lệ gặp trong 5Y |
| :--- | :--- | :--- | :---: |
| **A. Siêu sóng (`TP3_FULL`)** | `0h`: Khớp Limit (`-0.25 USDT` phí) → `3h`: đạt `+0.45R` dời BE → `8h`: chạm `TP1` (`+7.00 USDT`) → `16h`: chạm `TP2` (`+12.25 USDT`), SL lên `TP1` → `34h`: chạm `TP3` (`+16.88 USDT`) | **Lãi ròng `+35.83 USDT` (`+2.87R`)** | **`5.7%`** (`215` lần → thu `+7,703 USDT`) |
| **B. Rướn nửa đường quay đầu (`SOFT_BE`)** | `0h`: Khớp Limit → `5h`: chạy được `+0.55R` → **Bot dời SL về `Entry ± 0.15%`** → `9h`: BTC giật tin quay đầu chạm `Entry ± 0.15%` | **Thoát lãi nhẹ `+0.24 USDT`** *(thay vì lỗ `-12.80 USDT` như bản cũ!)* | **`44.2%`** (`1,682` lần → thu `+407 USDT`) |
| **C. Đi ngang ù lì 24h (`TIME_STOP_24H`)** | `0h`: Khớp Limit → `1h–23h`: giá bò loanh quanh `-0.3R` đến `+0.4R` chưa tới `TP1` → **Đúng `24h`: Bot đóng Market & giải phóng slot** | **Trung bình `+3.30 USDT/lệnh`** (`67%` số lệnh đóng dương nhẹ) và rảnh slot bắt sóng mới | **`27.1%`** (`1,030` lần → thu `+3,394 USDT`) |
| **D. Sai ngay từ đầu (`FULL_SL`)** | `0h`: Khớp Limit → Giá đi thẳng 1 mạch ngược xu hướng về `-1.0R` trước khi chạm `+0.45R` | **Lỗ đúng `-12.80 USDT` (`-2.56%` vốn gồm phí)** — dừng sạch sẽ, không gồng lỗ | **`13.3%`** (`506` lần → `-6,477 USDT`) |

---

## 7. CẨM NANG 10 BƯỚC GIAO DỊCH BẰNG TAY (BỎ TÚI KHÔNG CẦN BOT)

1. **Mỗi 4 giờ (`03h, 07h, 11h, 15h, 19h, 23h` VN):** Xem `BTCUSDT 4H` nằm trên hay dưới `EMA20`/`EMA50` → Quyết định hôm nay chỉ tìm kèo **LONG** hay **SHORT**. Bỏ qua nếu BTC vừa giật nến 1H quá gắt hoặc sắp ra tin CPI/FOMC trong 20 phút.
2. **Chọn coin dẫn dắt:** Nhìn bảng tăng/giảm 7–14 ngày của 20 coin top. LONG chỉ lấy Top 3–5 coin khỏe nhất; SHORT chỉ lấy Top 3–5 coin yếu nhất. Kiểm tra `Funding Rate` không được quá nóng cùng chiều.
3. **Đo `SL` theo `ATR 4H` (`1.7 * ATR_4H`, trong khung `2.0% – 5.5%`):** Tuyệt đối đo `SL` trước khi chọn tiền vào lệnh.
4. **Tính đúng Size:** `Giá_trị_lệnh = (Vốn × 2.5%) / (%_SL)`. Chỉnh đòn bẩy bằng `0.75 / %_SL` (tối đa `20x`).
5. **Đặt lệnh chờ `Limit Post-Only`:** Đặt tại `EMA20` / `EMA50` 2H–4H (hồi `0.35% – 2.5%` so với giá hiện tại). Không bao giờ bấm Market đuổi; 10 tiếng không khớp thì hủy.
6. **Gắn đủ giáp ngay khi khớp:** `1 SL @ 1R` + `3 TP Limit (35% @ 1.6R, 35% @ 2.8R, 30% @ 4.5R)`.
7. **Khóa trần 3 lệnh mở:** Tuyệt đối không mở thêm lệnh thứ 4 khi đang giữ 3 lệnh.
8. **Chạm `0.45R` → Dời Hòa Vốn (`Entry ± 0.15%`):** Tính sẵn mốc giá `Entry ± 0.45 * (|Entry - SL|)` và cài chuông báo trên TradingView.
9. **Hết 24 giờ chưa chạm `TP1` → Đóng Market ngay:** Bấm hẹn giờ 24h lúc khớp lệnh. Hết giờ chưa chốt TP1 thì đóng tay dứt khoát không tiếc.
10. **Sau `TP2`:** Dời SL lên đúng giá `TP1`, phần `30%` cuối thả chạy theo `Trailing ~2.5%–3.0%` tới `4.5R`.
