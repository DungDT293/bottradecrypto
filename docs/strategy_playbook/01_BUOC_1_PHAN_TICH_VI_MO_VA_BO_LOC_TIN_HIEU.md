# 01. BƯỚC 1 — TOÁN HỌC CHỈ BÁO, BỘ LỌC VĨ MÔ 5 TẦNG & ĐẶT LỆNH `MAKER LIMIT`

Mục tiêu của Bước 1 là **loại bỏ 95% nhiễu thị trường trước khi đồng tiền rời khỏi ví**, chỉ giữ lại những thiết lập hội tụ đủ: **đồng thuận xu hướng lớn + dẫn dắt tương đối liên thị trường + không bị đám đông quá tải + vào lệnh ở giá hồi tối ưu với phí Maker**.

Mã nguồn đối chiếu trực tiếp: [market_regime_shield.py](file:///d:/TOOL%20DUNG%20CODE/bottradecrypto/risk/market_regime_shield.py) và [quantum_ai_engine.py](file:///d:/TOOL%20DUNG%20CODE/bottradecrypto/services/quantum_ai_engine.py).

---

## 1. KỶ LUẬT DỮ LIỆU ĐẦU VÀO (`ZERO-LOOKAHEAD HYGIENE`)

Trước khi tính bất kỳ công thức nào, mọi chuỗi nến `1H`, `2H`, `4H`, `1D` lấy từ Binance Futures (`/fapi/v1/klines`) đều đi qua hàm `filter_closed_klines()`:
- Kiểm tra thời gian đóng nến `close_time_ms` (`k[6]`).
- **Chỉ giữ lại nến có `k[6] <= now_ms`** (tuyệt đối loại bỏ cây nến đang chạy chưa đóng cửa, tránh hiện tượng tín hiệu "nhấp nháy lúc có lúc mất" giữa cây nến).
- Trong backtest và live, `BTCUSDT` luôn được phân tích trước tiên để lấy bối cảnh vĩ mô cho toàn bộ `26` altcoins còn lại trong watchlist ([config.yaml](file:///d:/TOOL%20DUNG%20CODE/bottradecrypto/config.yaml#L7-L34)).

---

## 2. CÔNG THỨC TOÁN HỌC ĐẦY ĐỦ CỦA TỪNG CHỈ BÁO NỀN TẢNG

Để bạn có thể tự kiểm tra lại hoặc lập trình lại hoàn toàn độc lập, dưới đây là công thức chính xác từng dòng mà hệ thống sử dụng:

### 2.1. Đường trung bình hàm mũ `EMA(n)` (`calculate_ema`)
- Khởi tạo giá trị đầu bằng trung bình cộng `n` nến đầu: `EMA_0 = mean(closes[:n])`.
- Hệ số làm mượt: `k = 2.0 / (n + 1)`.
- Với mỗi nến tiếp theo: `EMA_t = close_t * k + EMA_{t-1} * (1 - k)`.
- Áp dụng cho: `EMA20` & `EMA50` trên `1H`, `2H`, `4H`; `EMA50` & `EMA200` trên `1D`.

### 2.2. Chỉ số sức mạnh tương đối `RSI(14)` (`calculate_rsi` — chuẩn Wilder)
- Tính chênh lệch từng nến: `delta_i = close_{i+1} - close_i`.
- Tách `gain = max(delta, 0)` và `loss = max(-delta, 0)`.
- Khởi tạo trên 14 nến đầu: `avg_gain = mean(gains[:14])`, `avg_loss = mean(losses[:14])`.
- Làm mượt Wilder cho các nến tiếp theo:
  `avg_gain = (avg_gain * 13 + gain_i) / 14`
  `avg_loss = (avg_loss * 13 + loss_i) / 14`
- `RS = avg_gain / avg_loss`, `RSI = 100 - 100 / (1 + RS)`.

### 2.3. Biên độ biến động thực tế `ATR(14)` (`calculate_atr`)
- Với mỗi nến `i`: `TR_i = max(High_i - Low_i, |High_i - Close_{i-1}|, |Low_i - Close_{i-1}|)`.
- Giá trị `ATR(14) = mean(TR[-14:])` (trung bình 14 nến đã đóng gần nhất).

### 2.4. Chỉ số xu hướng `ADX(14)` (`calculate_adx` — làm mượt Wilder)
- Tính `+DM = up if (up > dn and up > 0) else 0` (`up = H_i - H_{i-1}`) và `-DM = dn if (dn > up and dn > 0) else 0` (`dn = L_{i-1} - L_i`).
- Làm mượt Wilder `14` kỳ cho `ATR`, `+DM`, `-DM`.
- `+DI = 100 * (+DM_smooth / ATR_smooth)`, `-DI = 100 * (-DM_smooth / ATR_smooth)`.
- `DX = 100 * |+DI - -DI| / (+DI + -DI)`.
- Làm mượt Wilder `14` kỳ trên `DX` thu được **`ADX(14)`**.
- **Ngưỡng áp dụng:** `adx_4h >= 18.0` (Hybrid Pullback) hoặc `adx_4h >= 20.0` (Donchian Breakout).

### 2.5. Số mũ Hurst `H` (`calculate_hurst_exponent` — DFA trên lợi suất 4H)
Dùng cho `MarketRegimeShield` đo độ bền xu hướng của Bitcoin trên khung `4H`:
1. Lấy chuỗi sai phân giá `rets = diff(closes_4h)`, khử trung bình và lấy tổng tích lũy `Y = cumsum(rets - mean(rets))`.
2. Chia `Y` thành 8 kích thước cửa sổ logarit từ `min_lag` đến `n // 3`. Với mỗi cửa sổ cỡ `s`, khớp đường xu hướng tuyến tính bậc 1 trên từng đoạn rồi tính sai số bình phương trung bình `F(s) = sqrt(mean(RMS^2))`.
3. Khớp hồi quy `log(F(s))` theo `log(s)` → Hệ số góc chính là **`Hurst Exponent (H)`**, kẹp trong `[0.05, 0.95]`:
   - `H > 0.52` và `ADX >= 25`: Thị trường có quán tính xu hướng (`PERSISTENT_TREND`).
   - `H < 0.48`: Thị trường dao động hồi quy trung bình (`MEAN_REVERTING`).
   - `0.48 <= H <= 0.52`: Bước đi ngẫu nhiên (`RANDOM_WALK_CHOP`).

### 2.6. Khiên Ngắt Mạch Biến Động `4.5-Sigma` (`check_volatility_circuit_breaker`)
Chống sập/giật thiên nga đen khi chỉ báo 4H bị trễ:
1. Lấy tối đa **480 nến 1H gần nhất (20 ngày)** của `BTCUSDT`, tính log-return `r_i = ln(C_i / C_{i-1})`.
2. Tính trung bình `mu` và độ lệch chuẩn mẫu `sigma` trên `479` nến trước đó (loại nến cuối khỏi mẫu tham chiếu).
3. Tính điểm Z của cây nến 1H vừa đóng: `z_score = |r_latest - mu| / sigma`.
4. Nếu **`z_score >= 4.5`** → Kích hoạt **`VOLATILITY_HALT`**, đóng băng mở mọi lệnh mới trong **`4 giờ`** (`14,400` giây).

### 2.7. Xếp hạng Sức mạnh Tương đối `RS Rank 7d & 14d` (`compute_4h_bundle` + `apply_cross_sectional_rs_ranks`)
Trên chuỗi nến `4H` đã đóng (mỗi ngày có `6` nến `4H`, `7 ngày = 42 nến`, `14 ngày = 84 nến`):
1. Lợi suất chuẩn hóa theo độ biến động của từng coin `i`:
   - `ret_7d_vol_adj = ((C4[-1] / C4[-43]) - 1) / max(std(pcts_42) * sqrt(42), 0.02)`
   - `ret_14d_vol_adj = ((C4[-1] / C4[-85]) - 1) / max(std(pcts_84) * sqrt(84), 0.03)`
2. Sắp xếp toàn bộ rổ coin tăng dần theo chỉ số trên và gán phân vị `0.0000 .. 1.0000`:
   `rs_rank = rank_index / (N - 1)` (yếu nhất = `0.0`, mạnh nhất = `1.0`).

---

## 3. MA TRẬN QUYẾT ĐỊNH 5 TẦNG LỌC (`evaluate_hybrid_limit_pullback`)

Hàm `evaluate_hybrid_limit_pullback()` là lõi chính tạo ra gần như toàn bộ lợi nhuận bền vững của hệ thống. Một đồng coin **chỉ được mở lệnh khi VƯỢT QUA ĐỒNG THỜI CẢ 5 TẦNG** dưới đây (trượt bất kỳ ô nào → loại ngay lập tức):

| Tầng lọc | Điều kiện cho **LONG** | Điều kiện cho **SHORT** | Lý do định lượng |
| :--- | :--- | :--- | :--- |
| **0. Guard hệ thống** | Không `VOLATILITY_HALT`, không trong cửa sổ tin vĩ mô (`-20m/+15m`), `sym != BTCUSDT` (trừ khi bật `champ_allow_btc_trade`) | Giống bên LONG | BTC làm chuẩn vĩ mô; thực nghiệm 5Y cho thấy trade trực tiếp BTC lỗ `-9.98 USDT` |
| **1A. Cấu trúc 4H bản thân coin** | `trend_4h == "BULLISH"` (`C4 > EMA50_4H` và `EMA20_4H >= EMA50_4H`) | `trend_4h == "BEARISH"` (`C4 < EMA50_4H` và `EMA20_4H <= EMA50_4H`) | Cấm đánh ngược xu hướng trung hạn 4H |
| **1B. Đồng thuận BTC 4H** | `btc_trend_4h == "BULLISH"` | `btc_trend_4h == "BEARISH"` | Chặn 100% lệnh Altcoin ngược sóng BTC |
| **1C. Cổng mềm 1D EMA200** | Cả coin & BTC: `close_1d >= EMA200_1D * 0.98` | Cả coin & BTC: `close_1d <= EMA200_1D * 1.02` | Tránh bắt đáy trong siêu downtrend ngày / short đỉnh trong siêu uptrend ngày |
| **1D. Chống dao rơi / giật nến 2H** | Cấm nếu `knife_2h_drop_atr >= 1.5` (hoặc `C2 < EMA20_2H`, `RSI_2H < 35`, `drop >= 1.1 ATR`) | Cấm nếu `knife_2h_spike_atr >= 1.5` (hoặc `C2 > EMA20_2H`, `RSI_2H > 65`, `spike >= 1.1 ATR`) | Không đứng chắn đầu xe tải đang lao |
| **2. ADX & Chống Spike** | `adx_4h >= 18.0`, `vol_ratio < 2.8`, `|chg_24h| < 16.0%` | Giống bên LONG | Bỏ thị trường đi ngang yếu ớt và nến FOMO đột biến |
| **3. Sức mạnh Tương đối (`RS`)** | **Top 30% khỏe nhất:** `rs_rank_14d >= 0.70` VÀ `rs_rank_7d >= 0.50` | **Bottom 30% yếu nhất:** `rs_rank_14d <= 0.30` VÀ `rs_rank_7d <= 0.50` | LONG đồng dẫn sóng; SHORT đồng gãy yếu nhất |
| **4. Funding Crowding** | Chặn nếu `funding >= +0.0005` (`+0.05%`) HOẶC `funding_z >= +2.2` | Chặn nếu `funding <= -0.00035` (`-0.035%`) HOẶC `funding_z <= -2.0` | Tránh bẫy thanh lý squeeze khi phe cùng chiều quá đông |
| **5A. Kích hoạt 2H (`trig`)** | `EMA20_2H >= EMA50_2H * 0.996`, `price > EMA50_4H`, `35 <= RSI_2H <= 65` | `EMA20_2H <= EMA50_2H * 1.004`, `price < EMA50_4H`, `35 <= RSI_2H <= 65` | Xu hướng ngắn hạn 2H đồng pha 4H nhưng chưa quá mua/quá bán |
| **5B. Vùng Pullback Limit** | Tìm mốc cao nhất `max(candidates)` nằm trong **`[0.975*p , 0.9965*p]`** (`-0.35%` đến `-2.50%`) | Tìm mốc thấp nhất `min(candidates)` nằm trong **`[1.0035*p , 1.025*p]`** (`+0.35%` đến `+2.50%`) | Bắt buộc hồi về EMA20/50 hoặc Order Block mới khớp Maker |

*(Danh sách các mốc kỹ thuật được quét tìm hợp lưu ở Tầng 5B gồm 6 ứng viên: `EMA20_2H`, `EMA20_4H`, `EMA50_2H`, `EMA20_1H`, `EMA50_1H` và cạnh vùng `Order Block`).*

---

## 4. CƠ CHẾ ĐẶT LỆNH `MAKER POST-ONLY (GTX)` & XỬ LÝ MÃ `-5022`

Sau khi vượt cả 5 tầng filters và qua Bước 2 Sizing, bot đẩy lệnh Limit lên sàn qua `create_standard_order(order_type=LIMIT, post_only=True)`:
1. **`timeInForce = GTX` (Good-Til-Crossing / Post-Only):** Bắt buộc lệnh phải nằm vào sổ lệnh chờ khớp với tư cách **Maker** (phí thấp, không trượt giá).
2. **Bảo vệ chống khớp nhầm Taker (`-5022 POST_ONLY`):** Nếu đúng tích tắc gửi lệnh lên sàn mà giá thị trường đã chạy chạm tới điểm Limit → Binance từ chối lệnh bằng mã `-5022` → Bot ghi nhận `GTX_POST_ONLY_REJECTED` và **bỏ qua kèo đó**, tuyệt đối không tự đổi sang lệnh Market đuổi giá.
3. **Quản lý tuổi lệnh chờ (`TTL = 10 giờ`):** Mọi lệnh `LIMIT` ở trạng thái `ENTRY_PENDING` quá `ai_pullback_entry_ttl_seconds: 36000` (`10` tiếng) mà chưa khớp sẽ tự động hủy để không khớp nhầm kèo hết hạn khi thị trường đã đổi pha.
4. **Chống đặt chồng lệnh (`Duplicate Limit Guard`):** Trước khi đặt Limit mới, bot kiểm tra `get_open_orders(sym)` — nếu trên sàn đang có sẵn 1 lệnh `LIMIT` chờ khớp của đồng coin đó → bỏ qua ngay.

---

## 5. HAI BÀI TOÁN THỰC TẾ: 1 KÈO ĐƯỢC DUYỆT VS 1 KÈO BỊ CHẶN

### Ví dụ A — Kèo ĐƯỢC DUYỆT (`OPUSDT SHORT` sáng `30/11/2026`)
- `BTCUSDT` khung 4H: giá nằm dưới EMA50, EMA20 < EMA50 → `btc_trend_4h = BEARISH`.
- `OPUSDT`: `trend_4h = BEARISH`, `adx_4h = 22.1 >= 18.0`, `vol_ratio = 1.15 < 2.8`, `|chg_24h| = 1.9%`.
- `RS Rank`: `OPUSDT` thuộc nhóm yếu nhất rổ (`rs_rank_14d <= 0.30`, `rs_rank_7d <= 0.50`).
- `Funding Rate`: quanh mức cân bằng (không âm sâu dưới `-0.035%`).
- `Vùng Pullback`: giá hiện tại đang ở `~0.0688`, các đường EMA 2H/4H hội tụ tại `0.0695` (cao hơn `+1.02%`, nằm đẹp trong `[+0.35%, +2.50%]`).
- **Kết quả:** Bot đặt **`SELL LIMIT (GTX) OPUSDT @ 0.0695`**. Lúc `08:16:07`, giá hồi nhẹ chạm `0.0695`, lệnh khớp chuẩn xác vai trò Maker với `0` trượt giá!

### Ví dụ B — Kèo BỊ CHẶN (`XYZUSDT LONG` khi thấy nến 1H rút chân đẹp)
- Giả sử `XYZUSDT` có mẫu hình tăng đẹp trên 1H (`RSI_1H = 42`, bật từ `EMA50_1H`), nhưng:
  1. `btc_trend_4h` đang là `BEARISH`, HOẶC
  2. `rs_rank_14d` của `XYZUSDT` chỉ ở mức `0.45` (nằm nửa yếu hơn thị trường, `< 0.70`), HOẶC
  3. `funding_rate` của `XYZUSDT` đang `+0.08%` (`>= +0.05%`, phe Long fomo trả phí quá cao).
- **Kết quả:** Tầng 1B / Tầng 3 / Tầng 4 **chặn đứng ngay lập tức**, tránh cho bạn một lệnh "bắt đáy ngược sóng hoặc dính Long Squeeze".
