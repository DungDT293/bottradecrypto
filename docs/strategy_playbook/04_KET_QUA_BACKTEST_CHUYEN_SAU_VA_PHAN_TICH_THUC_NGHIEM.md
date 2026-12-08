# 04. DỮ LIỆU BACKTEST ĐẦY ĐỦ 62 THÁNG (`2021–2026`), TỪNG COIN & RỦI RO THỰC CHIẾN

Tài liệu này lưu trữ **toàn bộ bằng chứng số học thực nghiệm** từ 3 bộ script kiểm chứng trong thư mục scratch ([backtest_tp1_be_comparison.py](file:///C:/Users/Admin/.gemini/antigravity/brain/892fef53-13ba-4f16-b79f-a9e279f40774/scratch/backtest_tp1_be_comparison.py), [backtest_wide_365d.py](file:///C:/Users/Admin/.gemini/antigravity/brain/892fef53-13ba-4f16-b79f-a9e279f40774/scratch/backtest_wide_365d.py), [backtest_5y_analytics.py](file:///C:/Users/Admin/.gemini/antigravity/brain/892fef53-13ba-4f16-b79f-a9e279f40774/scratch/backtest_5y_analytics.py)).

---

## 1. CHUẨN KIỂM ĐỊNH KHOA HỌC (CÁC GIẢ ĐỊNH BẢO THỦ)

1. **Dữ liệu nến thật 100% Binance USD-M Futures:** Không dùng giá đóng cửa giả định; tải đủ `1H`, `2H`, `4H`, `1D` của từng cặp từ `2021-11` đến `2026-12` (`44,159` nến `1H` cho hầu hết các cặp).
2. **Bảo thủ trong cùng nến 1H (`Worst-Case Intrabar Ordering`):** Nếu trong cùng 1 giờ, râu nến chạm cả `SL` và `TP`, bộ mô phỏng **luôn xử lý dính SL trước**.
3. **Tính đủ phí sàn `0.04%` mỗi chiều** trên toàn bộ giá trị vị thế (`Notional`), kể cả trên các lệnh hòa vốn `BE ± 0.15%`.
4. **Không rò rỉ dữ liệu tương lai (`Zero-Lookahead`):** Tín hiệu ở thời điểm `T` chỉ dùng các nến có `close_time <= T`.

---

## 2. ĐỘ NHẠY THAM SỐ: VÌ SAO CHỌN ĐÚNG `SOFT BE 0.45R + TIMESTOP 24H`?

### 2.1. Thử nghiệm 120 ngày (`15 coin`, `3,039` nến 1H): Hạ TP1 vs Soft BE
| Cấu hình thử nghiệm | Lệnh | WinRate | PF | Net (`5,000 USDT` gốc) | MaxDD | Kết luận |
| :--- | :---: | :---: | :---: | :---: | :---: | :--- |
| Baseline (`TP1=1.6R`, Strict BE) | 80 | 50.0% | 1.65 | `+114.77%` (`+5,738.5 USDT`) | 23.39% | Bị kẹt nhiều lệnh quay đầu |
| Hạ `TP1=1.2R` (Strict BE) | 89 | 53.9% | 1.58 | `+106.29%` (`+5,314.7 USDT`) | 18.04% | Giảm lãi & PF do chốt non |
| Hạ `TP1=1.0R` (Strict BE) | 87 | 57.5% | 1.68 | `+115.21%` (`+5,760.6 USDT`) | 19.81% | Cải thiện quá ít |
| `TP1=1.6R + SoftBE @ 0.60R` | 125 | 72.0% | 1.88 | `+143.54%` (`+7,177.0 USDT`) | **14.62%** | Giữ sóng lớn + giảm DD mạnh |

### 2.2. Thử nghiệm 371 ngày (`25 coin`, `8,919` nến 1H, vốn `500 USDT` lãi kép): Quét ngưỡng Soft BE & Time-Stop
```mermaid
xychart-beta
    title "So sánh WinRate (%) [Cột] vs Max Drawdown (%) [Đường] - 371 ngày (25 coin)"
    x-axis ["Baseline", "BE 0.60R", "BE 0.45R", "BE 0.40R", "0.60+TS24", "0.45+TS24", "0.40+TS24"]
    y-axis "Tỷ lệ (%)" 0 --> 90
    bar [48.2, 72.0, 76.2, 80.2, 70.7, 78.3, 79.1]
    line [41.5, 27.4, 31.1, 29.7, 20.1, 19.4, 29.7]
```

| Cấu hình | Lệnh | WinRate | Full SL | TimeStop | PF | Tháng dương | MaxDD (`500 USDT`) | Lãi 1 năm (lãi kép) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :--- |
| Baseline (`Strict BE`) | 218 | 48.2% | 113 | 0 | 1.51 | `9/13` | `41.53%` (`~208 USDT`) | `+270.12%` (`+1,351 USDT`) |
| `SoftBE @ 0.60R` | 428 | 72.0% | 120 | 0 | 1.56 | `11/13` | `27.42%` (`~137 USDT`) | `+416.96%` (`+2,085 USDT`) |
| `SoftBE @ 0.45R` | 520 | 76.2% | 124 | 0 | 1.59 | `9/13` | `31.14%` (`~156 USDT`) | `+396.22%` (`+1,981 USDT`) |
| `SoftBE @ 0.40R` | 565 | 80.2% | 112 | 0 | 1.99 | `11/13` | `29.69%` (`~148 USDT`) | `+864.46%` (`+4,322 USDT`) |
| `SoftBE 0.60R + TS 24h` | 748 | 70.7% | 117 | 289 | 2.11 | `12/14` | `20.09%` (`~100 USDT`) | `+3,893.67%` (`+19,468 USDT`) |
| **`SoftBE 0.45R + TS 24h`** | **799** | **78.3%** | **99** | **225** | **2.69** | **`13/14`** | **`19.41%` (`~97 USDT`)** | **`+5,813.45%` (`+29,067 USDT`)** |
| `SoftBE 0.40R + TS 24h` | 903 | 79.1% | 110 | 236 | 2.71 | `11/13` | `29.66%` (`~148 USDT`) | `+7,238.79%` (`+36,194 USDT`) |

*(Lưu ý thực nghiệm thêm từ đợt 120d: Bật `Basket Lock 1.8%` tuy đẩy tổng giao dịch lên 551–660 lệnh nhưng khiến `MaxDD` vọt lên `27.7% – 33.4%` nên bị loại bỏ).*

---

## 3. BẢNG ĐẦY ĐỦ TOÀN BỘ 62 THÁNG TRONG 5 NĂM (`2021-11` → `2026-12`)

Dưới đây là kết quả thực tế từng tháng của **`SoftBE 0.45R + TimeStop 24h`** khi giữ cố định **vốn `500 USDT` (`12.50 USDT` rủi ro/lệnh, không lãi kép)**. Format ô: `Lãi/Lỗ USDT (Số lệnh)`.

| Năm | T1 | T2 | T3 | T4 | T5 | T6 | T7 | T8 | T9 | T10 | T11 | T12 | Tổng Năm |
| :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **2021** | — | — | — | — | — | — | — | — | — | — | `-1` *(7)* | `+187` *(70)* | **`+186 USDT`** |
| **2022** | `+341` *(62)* | `+91` *(64)* | `+156` *(48)* | `+201` *(70)* | **`+377`** *(80)* | `+194` *(53)* | `+84` *(87)* | `+72` *(67)* | `+8` *(45)* | `+201` *(47)* | `+225` *(37)* | `+73` *(43)* | **`+2,023 USDT`** |
| **2023** | `+258` *(61)* | `+36` *(55)* | `+164` *(54)* | `+82` *(84)* | **`-75`** *(45)* | `+126` *(63)* | `+117` *(60)* | `+239` *(74)* | **`-15`** *(59)* | `+182` *(83)* | `+119` *(81)* | `+234` *(67)* | **`+1,467 USDT`** |
| **2024** | `+213` *(53)* | `+240` *(64)* | `+156` *(77)* | **`-6`** *(86)* | `+41` *(70)* | `+141` *(64)* | `+172` *(56)* | `+286` *(60)* | `+142` *(67)* | `+45` *(93)* | `+329` *(94)* | `+164` *(88)* | **`+1,923 USDT`** |
| **2025** | `+113` *(79)* | `+70` *(62)* | `+59` *(50)* | `+82` *(67)* | `+139` *(56)* | `+195` *(75)* | `+290` *(77)* | `+37` *(71)* | `+206` *(71)* | `+159` *(40)* | `+242` *(59)* | `+134` *(55)* | **`+1,726 USDT`** |
| **2026** | `+225` *(63)* | `+112` *(39)* | `+67` *(62)* | `+94` *(56)* | `+158` *(29)* | `+253` *(47)* | `+94` *(43)* | `+236` *(80)* | `+159` *(68)* | `+121` *(46)* | `+375` *(68)* | **`-38`** *(3)* | **`+1,855 USDT`** |

### Nhận xét trọng yếu từ bảng 62 tháng
- **Tỷ lệ tháng dương đạt `57 / 62` tháng (`91.9%`).**
- **5 tháng âm duy nhất trong suốt 5 năm** chỉ gồm: `2021-11 (-1 USDT, 7 lệnh khởi động)`, `2023-05 (-75 USDT, nặng nhất 5 năm)`, `2023-09 (-15 USDT)`, `2024-04 (-6 USDT)` và `2026-12 (-38 USDT, mới chạy 3 lệnh đầu tháng)`.
- **Không có chuỗi 2 tháng âm liên tiếp nào suốt cả 5 năm!** (Thậm chí tháng `06/2023` ngay sau tháng tệ nhất `05/2023` đã bật lại `+126 USDT`).
- **Mùa Downtrend 2022 vẫn kiếm `+2,023 USDT`** nhờ bộ lọc `BTC BEARISH` + Short Bottom 30% coin yếu nhất (`+5,156.82 USDT` từ phía SHORT trên 5 năm, song hành cùng `+4,022.33 USDT` từ phía LONG).

---

## 4. HIỆU SUẤT TỪNG ĐỒNG COIN TRONG 5 NĂM (`FIXED 500 USDT`)

| Hạng | Cặp Coin | Số lệnh (`N`) | WinRate | Tổng lãi 5 năm | Hạng | Cặp Coin | Số lệnh (`N`) | WinRate | Tổng lãi 5 năm |
| :---: | :--- | :---: | :---: | :---: | :---: | :--- | :---: | :---: | :---: |
| 1 | **`ETHUSDT`** | 344 | 76.5% | **`+908.12 USDT`** | 10 | **`ATOMUSDT`** | 223 | 78.5% | `+504.37 USDT` |
| 2 | **`BNBUSDT`** | 234 | 76.1% | **`+861.34 USDT`** | 11 | **`AVAXUSDT`** | 250 | 77.2% | `+495.69 USDT` |
| 3 | **`ADAUSDT`** | 255 | **83.9%** | **`+856.74 USDT`** | 12 | **`AAVEUSDT`** | 211 | 78.7% | `+402.86 USDT` |
| 4 | **`SOLUSDT`** | 300 | 80.3% | **`+744.15 USDT`** | 13 | **`ETCUSDT`** | 139 | 79.9% | `+363.12 USDT` |
| 5 | **`DOGEUSDT`** | 230 | 78.3% | **`+697.36 USDT`** | 14 | **`LINKUSDT`** | 208 | 76.4% | `+335.85 USDT` |
| 6 | **`OPUSDT`** | 164 | **81.7%** | **`+609.93 USDT`** | 15 | **`FILUSDT`** | 137 | 76.6% | `+312.05 USDT` |
| 7 | **`UNIUSDT`** | 200 | 78.0% | `+534.01 USDT` | 16 | **`NEARUSDT`** | 216 | 73.1% | `+272.05 USDT` |
| 8 | **`DOTUSDT`** | 215 | 80.5% | `+531.34 USDT` | 17 | **`LTCUSDT`** | 166 | 77.7% | `+238.71 USDT` |
| 9 | **`XRPUSDT`** | 244 | 74.6% | `+521.44 USDT` | 18 | **`BTCUSDT`** | 68 | 60.3% | **`-9.98 USDT`** *(Đã khóa)* |

> **Kết luận vàng:** **17/17 Altcoins** đều tạo lợi nhuận dương rõ rệt (`+238` đến `+908 USDT`), chứng minh edge không hề phụ thuộc may rủi vào 1–2 đồng coin đơn lẻ; trong khi chính `BTCUSDT` âm nhẹ (`-9.98 USDT`), xác nhận tuyệt đối sự đúng đắn của quy tắc **`champ_allow_btc_trade: false`**.

---

## 5. CASE STUDY THỰC TẾ `30/11 – 01/12/2026` & 4 RỦI RO THỰC CHIẾN

### 5.1. Case Study `30/11 – 01/12/2026`
- Ba lệnh SHORT mở sáng `30/11` (`AAVEUSDT @ 92.17`, `AVAXUSDT @ 6.424`, `OPUSDT @ 0.0695`) đạt tổng đỉnh **`+105.55 USDT`** lúc `09:17` (`+0.32R`, `+0.37R`, `+0.42R`), chưa đạt `SoftBE 0.60R` cũ và không có `TimeStop 24h`, nên đến `07:26` sáng `01/12` bị thị trường hồi tăng kéo xuống **`-146.76 USDT`**.
- Với cấu hình mới vừa nạp (`SoftBE 0.45R + TimeStop 24h`), mọi vị thế sau này hoặc được dời hòa vốn sớm ngay khi đạt `0.45R`, hoặc tự động thoát giải phóng slot đúng giờ thứ `24`.

### 5.2. 4 Rủi ro thực tế & Cách kiểm soát
1. **Độ mịn giá 1 phút / tick vs nến 1H:** Râu nến 1 phút thực tế có thể quét `SoftBE 0.45R` nhiều hơn một chút so với backtest 1H. Nếu theo dõi thực tế 30 ngày thấy tỷ lệ thoát BE quá cao bất thường, chỉ điều chỉnh nhẹ `soft_be_r_multiple` về `0.48 – 0.50`, không hạ xuống dưới `0.45`.
2. **Trượt giá ở lệnh Market (`TimeStop 24h` & `SL Algo`):** Lệnh Limit GTX không bị trượt giá, nhưng khi TimeStop 24h đóng bằng `MARKET` hoặc dính SL lúc tin mạnh luôn có phí Taker + trượt giá `0.03% – 0.15%`.
3. **Phí Funding Rate 8h:** Lệnh giữ tới 24h sẽ qua tối đa 3 kỳ Funding; Tầng 4 đã lọc coin cực đoan nhưng vẫn nên theo dõi mục `Funding` trên lịch sử thu nhập Binance mỗi tuần.
4. **Trần thanh khoản khi lãi kép lớn:** Chỉ tái đầu tư lãi kép để đẩy vốn từ `500 USDT` lên vùng `5,000 – 20,000 USDT`, sau đó duy trì rút lãi định kỳ (chế độ Fixed-Risk) để khớp lệnh mượt không làm trượt sổ lệnh.
