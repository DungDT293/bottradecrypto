# 00. BẢN THIẾT KẾ TỔNG THỂ CHIẾN LƯỢC HYBRID QUANT (`SoftBE 0.45R + TimeStop 24h`)

> [!WARNING]
> **CẬP NHẬT KIỂM ĐỊNH THÁNG 12/2026:** Các số liệu backtest 5 năm (`+9,179 USDT`, `WinRate 77.8%`, `PF 2.15`, `MaxDD 6.30%`) trong bộ tài liệu `00–05` dưới đây **KHÔNG CÒN GIÁ TRỊ** do lỗi khớp Limit tức thì và lookahead 1H trong script cũ. Khi mô phỏng chuẩn thực tế, chiến lược `Hybrid + Donchian` hiện tại có `PF < 1.0`.  
> Vui lòng xem báo cáo kiểm định chính thức và các chiến lược thay thế có lợi thế thật (`Keltner 4H m=2.5`, `TSMOM Blend[7,14,21,30]`) tại **[QUANT_AUDIT_AND_NEW_ALPHA_REPORT_2026-12.md](../QUANT_AUDIT_AND_NEW_ALPHA_REPORT_2026-12.md)**.

> **Tên đầy đủ:** Hybrid Cross-Sectional Relative Strength + 4H/2H Trend Limit-Pullback kết hợp **Soft Breakeven (`0.45R`)** và **Stale Position Time-Stop (`24h`)**.  
> **Phiên bản chuẩn hóa:** `v2.9.6` (cập nhật ngày `01/12/2026`).  
> **Phạm vi kiểm chứng:** Walk-forward thực nghiệm trên dữ liệu nến thật Binance USD-M Futures trong **120 ngày (`15` coin)**, **371 ngày (`25` coin)** và **5 năm / `1,831` ngày (`2021–2026`, `18` coin, `~44,159` nến `1H`/coin)**.

---

## 1. BẢN ĐỒ TÀI LIỆU TOÀN TẬP (ĐỌC THEO THỨ TỰ)

Bộ tài liệu sao lưu này bám sát **100% logic thực thi trong mã nguồn** và **số liệu định lượng thực nghiệm** của riêng phương pháp mới:

| Tài liệu | Trọng tâm & Giá trị sử dụng | File mã nguồn đối chiếu trực tiếp |
| :--- | :--- | :--- |
| **[00_TONG_QUAN_CHIEN_LUOC.md](./00_TONG_QUAN_CHIEN_LUOC.md)** | Triết lý phương pháp, giải phẫu nguồn gốc lợi nhuận (`Profit Attribution`), bằng chứng 5 năm, sơ đồ kiến trúc E2E | Toàn bộ hệ thống |
| **[01_BUOC_1_PHAN_TICH_VI_MO_VA_BO_LOC_TIN_HIEU.md](./01_BUOC_1_PHAN_TICH_VI_MO_VA_BO_LOC_TIN_HIEU.md)** | Công thức toán học toàn bộ chỉ báo (`DFA Hurst`, `Wilder ADX`, `Volatility Halt 4.5σ`, `RS Rank 7d/14d`, `Funding Z-Score`), ma trận lọc 5 tầng, đặt lệnh `Post-Only GTX` & 2 bài toán chấm điểm mẫu | [quantum_ai_engine.py](file:///d:/TOOL%20DUNG%20CODE/bottradecrypto/services/quantum_ai_engine.py), [market_regime_shield.py](file:///d:/TOOL%20DUNG%20CODE/bottradecrypto/risk/market_regime_shield.py) |
| **[02_BUOC_2_QUAN_LY_VON_SIZING_VA_KHIEN_RUI_RO.md](./02_BUOC_2_QUAN_LY_VON_SIZING_VA_KHIEN_RUI_RO.md)** | Công thức SL theo `ATR 4H`, `Risk-Based Sizing`, `BTC Vol-Targeting`, `Smooth DD Throttle`, kẹp đòn bẩy chống cháy, bảng quy đổi 4 mức vốn (`100 / 500 / 2,000 / 5,000 USDT`) & Stress Test 7 lệnh thua liên tiếp | [risk_engine.py](file:///d:/TOOL%20DUNG%20CODE/bottradecrypto/risk/risk_engine.py), [gemini_autonomous_trader.py](file:///d:/TOOL%20DUNG%20CODE/bottradecrypto/services/gemini_autonomous_trader.py) |
| **[03_BUOC_3_CO_CHE_SOFT_BE_TIMESTOP_VA_CHOT_LOI.md](./03_BUOC_3_CO_CHE_SOFT_BE_TIMESTOP_VA_CHOT_LOI.md)** | Vòng đời lệnh, chốt lời `35/35/30`, toán học **SoftBE `0.45R`**, khiên `-2021`, **Time-Stop `24h`**, khóa lãi bậc thang Tier A/B/C, Trailing 30% Moonbag, **4 kịch bản giờ-theo-giờ** & Checklist đánh tay 10 bước | [reconciliation.py](file:///d:/TOOL%20DUNG%20CODE/bottradecrypto/execution/reconciliation.py), [order_manager.py](file:///d:/TOOL%20DUNG%20CODE/bottradecrypto/execution/order_manager.py), [trailing_tp_manager.py](file:///d:/TOOL%20DUNG%20CODE/bottradecrypto/execution/trailing_tp_manager.py) |
| **[04_KET_QUA_BACKTEST_CHUYEN_SAU_VA_PHAN_TICH_THUC_NGHIEM.md](./04_KET_QUA_BACKTEST_CHUYEN_SAU_VA_PHAN_TICH_THUC_NGHIEM.md)** | Bảng đầy đủ **62 tháng (`2021-11` → `2026-12`)**, bảng hiệu suất **18 coin**, kiểm định nhạy tham số, Case Study `30/11–01/12/2026` & 4 rủi ro thực chiến | Dữ liệu test `120d / 371d / 5Y` |
| **[05_KIEN_TRUC_HE_THONG_VAN_HANH_VA_XU_LY_SU_CO.md](./05_KIEN_TRUC_HE_THONG_VAN_HANH_VA_XU_LY_SU_CO.md)** | Kiến trúc Watchdog 24/7 + Desktop App (`lib.rs`, `router.py`, `api.ts`), cấu hình `config.yaml` hoàn chỉnh chú thích từng dòng, SOP backup/restore & xử lý 8 sự cố | [lib.rs](file:///d:/TOOL%20DUNG%20CODE/bottradecrypto/desktop/src-tauri/src/lib.rs), [router.py](file:///d:/TOOL%20DUNG%20CODE/bottradecrypto/backend/api/router.py), [config.yaml](file:///d:/TOOL%20DUNG%20CODE/bottradecrypto/config.yaml) |

---

## 2. TƯ DUY ĐỊNH LƯỢNG: TẠI SAO BỘ ĐÔI `SOFTBE 0.45R + TIMESTOP 24H` TẠO RA LỢI THẾ VƯỢT TRỘI?

Trước khi cải tiến, hệ thống dùng cơ chế thoát lệnh truyền thống (**`Strict BE`**: chỉ kéo SL về hòa vốn sau khi chạm `TP1 = 1.60R`, không có giới hạn thời gian giữ lệnh). Qua theo dõi lệnh thực tế và kiểm chứng lại trên toàn bộ lịch sử 5 năm, ta thu được **sự thật gây bất ngờ về mặt cấu trúc dòng tiền**:

### 2.1. Giải phẫu dòng tiền lợi nhuận 5 năm (`Baseline` vs `Phương án mới`)
Số liệu dưới đây trích nguyên bản từ bài test **5 năm trên vốn cố định `500 USDT` (`12.50 USDT` rủi ro/lệnh, không lãi kép)**:

| Loại điểm thoát lệnh | `Baseline (Strict BE)` — Số lệnh / Tổng PnL | `Mới (SoftBE 0.45R + TS 24h)` — Số lệnh / Tổng PnL | Tác động thực chất |
| :--- | :---: | :---: | :--- |
| **`TP3_FULL` (`4.50R`)** | `222` (`18.4%`) → **`+7,957.29 USDT`** | `215` (`5.7%`) → **`+7,703.46 USDT`** | **Giữ gần như trọn vẹn sóng lớn (`96.8%`)!** |
| **`BE_AFTER_TP2` (`2.80R`)** | `111` (`9.2%`) → **`+2,124.59 USDT`** | `127` (`3.3%`) → **`+2,429.56 USDT`** | **Tăng thêm `+305 USDT`** |
| **`BE_AFTER_TP1` (`1.60R`)** | `231` (`19.1%`) → **`+1,629.53 USDT`** | `244` (`6.4%`) → **`+1,722.52 USDT`** | **Tăng thêm `+93 USDT`** |
| **`TIME_STOP_24H` (`Đóng ở 24h`)** | `0` (`0%`) | `1,030` (`27.1%`) → **`+3,394.13 USDT`** (`690` lệnh thắng!) | **Thu thêm `+3,394 USDT` từ lệnh ù lì trước khi lật kèo!** |
| **`SOFT_BE` (`Khóa @ 0.45R`)** | `0` (`0%`) | `1,682` (`44.2%`) → **`+406.88 USDT`** (`+0.24 USDT/lệnh`) | **Chặn `1,682` nhịp rướn dở dang quay đầu thành lỗ!** |
| **`FULL_SL` (`Dính SL -1.0R`)** | `645` (`53.3%`) → **`-8,233.90 USDT`** | `506` (`13.3%`) → **`-6,477.41 USDT`** | **Giảm lỗ SL từ `-8,234` xuống `-6,477 USDT` dù đánh gấp 3.1x số lệnh!** |
| **TỔNG CỘNG 5 NĂM** | **`1,209` lệnh → `+3,496.29 USDT`** | **`3,804` lệnh → `+9,179.15 USDT`** | **Lãi tăng gấp `2.63x`, MaxDD giảm hơn `4 lần` (`26.25%` → `6.30%`)** |

### 2.2. Hai khám phá định lượng đắt giá nhất từ bảng trên
1. **Không đánh mất sóng lớn:** Nhiều người lo sợ dời hòa vốn sớm (`0.45R`) sẽ làm mất sạch các lệnh ăn `TP3 (4.5R)`. Số liệu 5 năm bác bỏ hoàn toàn nỗi lo đó: `TP3_FULL` ở phương án mới đạt `215` lần (`+7,703.46 USDT`), gần như bằng y hệt `222` lần (`+7,957.29 USDT`) của bản cũ — nhưng đồng thời nó giải cứu hàng loạt lệnh chỉ rướn được `0.45R – 1.2R` rồi quay đầu!
2. **`Time-Stop 24h` không phải "cắt lỗ bừa" — nó là cỗ máy thu hồi lãi & quay vòng vốn:**
   Trong `1,030` lệnh bị đóng tại giờ thứ 24 khi chưa tới `TP1`, có tới **`690` lệnh (`67%`) đóng trong trạng thái DƯƠNG** (nhiều lệnh đã kích hoạt SoftBE hoặc đang lãi `0.2R – 1.1R`), mang về tổng cộng **`+3,394.13 USDT`** (trung bình `+3.30 USDT`/lệnh) và kéo thời gian giữ lệnh trung bình (`AvgHold`) từ **`98.7 giờ` (~4.1 ngày)** xuống còn **`27.1 giờ` (~1.1 ngày)**.

---

## 3. SO SÁNH TOÀN DIỆN CÁC CHỈ SỐ RỦI RO & HIỆU SUẤT (5 NĂM)

| Thước đo định lượng | `Baseline (Strict BE)` | `Mới (SoftBE 0.45R + TS 24h)` | Ý nghĩa thực tế cho người cầm tiền |
| :--- | :---: | :---: | :--- |
| **WinRate tổng thể** | `46.65%` | **`77.76%`** | Tâm lý cực kỳ nhẹ nhàng, ít chuỗi thua dài |
| **WinRate chiều LONG / SHORT** | `45.6%` / `47.7%` | **`78.8%` / `76.8%`** | Cân bằng hoàn hảo cả thị trường tăng lẫn giảm |
| **Chuỗi thắng / thua dài nhất** | `9 thắng` / `13 thua` | **`35 thắng` / `7 thua`** | Giảm gần một nửa số lần thua liên tiếp tối đa |
| **Max Drawdown (Không lãi kép, vốn `500 USDT`)** | `26.25%` (`-131 USDT`) | **`6.30%` (`-31.5 USDT` đỉnh→đáy)** | Mức sụt giảm cực mỏng |
| **Max Drawdown (Có lãi kép `2.5%/lệnh`)** | `51.12%` | **`22.45%`** | Tránh thảm họa cháy/mất nửa tài khoản |
| **Thời gian sụt giảm lâu nhất (`Longest DD`)** | **`188.5 ngày` (> 6 tháng)** | **`41.2 ngày` (~6 tuần)** | Rất nhanh về bờ và lập đỉnh vốn mới |
| **Tháng tệ nhất trong 5 năm (vốn `500 USDT`)** | `-139.97 USDT` (`2023-02`) | **`-74.92 USDT` (`2023-05`)** | Tháng xấu nhất 5 năm chỉ âm ~15% vốn cố định |
| **Tháng tốt nhất trong 5 năm (vốn `500 USDT`)** | `+266.05 USDT` (`2022-11`) | **`+377.18 USDT` (`2022-05`)** | Ăn đậm cả trong các pha biến động mạnh nhất |
| **Số tháng có lãi / Tổng số tháng** | `44 / 61` (`72.1%`) | **`57 / 62` (`91.9%`)** | Chỉ có `5` tháng âm nhẹ trong suốt 5 năm |
| **Hiệu suất trên `BTCUSDT` vs `17 Altcoins`** | — | `BTC: -9.98 USDT` \| `17/17 Alt dương` | Xác nhận quy tắc **`champ_allow_btc_trade: false`** hoàn toàn chính xác! |

---

## 4. SƠ ĐỒ KIẾN TRÚC TỔNG THỂ (`END-TO-END SYSTEM ARCHITECTURE`)

```mermaid
flowchart TD
    SCAN["Chu kỳ 5 phút: Quét 27 coin Binance USD-M Futures"] --> HALT{"BTC 1H <= 4.5 sigma & ngoài giờ tin (-20m/+15m)?"}
    HALT -->|Bị chặn| WAIT1["Đứng ngoài bảo toàn vốn (VOLATILITY_HALT / MACRO_GUARD)"]
    HALT -->|An toàn| CAP{"Đang mở < 3 slot & Lỗ ngày < 5%?"}
    CAP -->|Đủ 3/3 slot| WAIT2["CAPITAL_SLOT_CAP: Chờ vị thế cũ đóng"]
    CAP -->|Còn slot| STEP1["BƯỚC 1: Lọc 5 Tầng (BTC 4H + 1D EMA200 + ADX>=18 + RS Rank + Funding Guard)"]
    STEP1 -->|Không đạt| WAIT2
    STEP1 -->|Đạt chuẩn| STEP2["BƯỚC 2: Tính SL (ATR 4H) + Sizing (2.0%-2.5% x Vol x DD) + Safe Lev (<= 20x)"]
    STEP2 --> LIM["Đặt Maker Limit GTX (Post-Only) tại vùng EMA/OB, TTL 10h"]
    LIM -->|"-5022 POST_ONLY"| WAIT2
    LIM -->|Khớp lệnh| PROT["Gắn 1 SL Algo STOP_MARKET + 3 TP Limit (35% @ 1.6R, 35% @ 2.8R, 30% @ 4.5R)"]
    PROT --> STEP3{"BƯỚC 3: Reconciliation Giám Sát Liên Tục"}
    STEP3 -->|"Chưa BE & Lãi >= +0.45R (>+0.3%)"| SBE["SOFT BE: Đặt SL mới Entry ± 0.15% (cách mark >= 0.4%) -> Hủy SL cũ"]
    STEP3 -->|"Tuổi lệnh >= 24h & Chưa TP1"| TS["TIME-STOP 24H: Hủy TP -> Market Close -> Hủy SL cũ -> Giải phóng Slot"]
    STEP3 -->|"Khớp TP1 (1.60R)"| TP1["Đút túi 35% -> Khóa BE & Mở khóa Tier A (+1.2%..+10%)"]
    TP1 -->|"Khớp TP2 (2.80R)"| TP2["Đút túi 35% -> Dời SL về TP1 -> Trailing 30% Moonbag (2.0%-4.5% ATR)"]
```
