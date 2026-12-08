# BÁO CÁO KIỂM ĐỊNH BACKTEST & NGHIÊN CỨU CHIẾN LƯỢC THẬT (THÁNG 12/2026)

Tài liệu này tổng hợp toàn bộ kết quả kiểm định khoa học (0 lookahead, khớp lệnh thật, tính đủ phí Taker `0.05%` + trượt giá `0.05%` hai chiều = `0.20%/vòng`, chia tách nghiêm ngặt In-Sample `2021-12 → 2024-06` và Out-of-Sample `2024-07 → 2026-12`) để làm chuẩn đối chiếu chính thức cho dự án.

Toàn bộ mã nguồn kiểm định và script nghiên cứu được lưu tại: [research/quant_audit_2026_12/](file:///d:/TOOL%20DUNG%20CODE/bottradecrypto/research/quant_audit_2026_12/).

---

## 1. Vì sao số liệu Backtest cũ `v2.9.6` (`+9,179$` / `+17k$/năm`) KHÔNG CÒN GIÁ TRỊ

Kiểm định lại [backtest_realistic.py](file:///d:/TOOL%20DUNG%20CODE/bottradecrypto/research/quant_audit_2026_12/backtest_realistic.py) và [signal_edge_audit.py](file:///d:/TOOL%20DUNG%20CODE/bottradecrypto/research/quant_audit_2026_12/signal_edge_audit.py) phát hiện 4 sai số cốt lõi trong bộ script cũ:

1. **Khớp Limit tức thì (lỗi lớn nhất):** Script cũ mở lệnh ngay tại giá Limit hồi `0.35%–2.5%` mà không kiểm tra giá có hồi về không và không có TTL `10h`. Khi bắt buộc Limit phải chạm xuyên `0.05%` mới khớp, lợi nhuận 5 năm rơi từ `+$9,179` (`PF 2.15`) xuống **`-$252` (`PF 0.98`)**.
2. **Lookahead 1H (`196,691` lần):** `idx_1h` đánh index theo `open_time` (`k[0]`) thay vì `close_time` (`k[6]`), nên `bisect_right` nhìn trước cây nến 1H chưa đóng.
3. **1D EMA200 tính sai:** Chỉ truyền `60` nến ngày (thực chất là EMA ~60).
4. **MaxDD sai đơn vị & thiếu phí Taker/trượt giá:** `6.30%` được tính trên đỉnh đã cộng lãi (thực chất là `$123.48 = 24.7%` vốn `$500` ở bản cũ), không tính Mark-to-Market và thiếu trượt giá `STOP_MARKET` / `MARKET`.

### Kết quả chạy chuẩn phương pháp hiện tại (`v2.9.8`: `Hybrid + Donchian20 4H + SoftBE 0.45R + Tier A/B + TS24h`) trên vốn `$5,000`
Script: [backtest_current_method_5k.py](file:///d:/TOOL%20DUNG%20CODE/bottradecrypto/research/quant_audit_2026_12/backtest_current_method_5k.py)

| Cấu hình (`Vốn $5,000`, `2021-11 → 2026-12`) | Lệnh (`Exp`) | WR | PF | Lãi/Lỗ ròng | Số dư cuối | MaxDD (MTM) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| Chỉ `Hybrid` (Fixed `2.5% = $125/lệnh`) | `3,042` (`1,398`) | `63.7%` | `0.95` | `-$5,365.07` | `-$365.07` | `$9,716.43` |
| Chỉ `Donchian20 4H` (Fixed `2.5% = $125/lệnh`) | `1,104` (`278`) | `61.4%` | `0.86` | `-$5,124.12` | `-$124.12` | `$7,546.62` |
| Gộp `Hybrid + Donchian` (Fixed `2.0% = $100/lệnh`) | `3,502` (`1,457`) | `63.4%` | `0.93` | `-$7,069.66` | `-$2,069.66` | `$9,584.16` |
| Gộp `Hybrid + Donchian` (Lãi kép `2.0%` NAV) | `3,502` (`1,457`) | `63.4%` | `0.91` | `-$4,318.70` | `$681.30` | `$5,040.08` (`90.2%`) |

Kiểm chứng độc lập trong [is_control_vs_hybrid.py](file:///d:/TOOL%20DUNG%20CODE/bottradecrypto/research/quant_audit_2026_12/is_control_vs_hybrid.py) cho thấy khi loại bỏ chồng lấn cửa sổ thời gian, `Hybrid` có `t-stat` chỉ quanh `0` (`-0.20` đến `+0.35`) và không vượt nhóm đối chứng đánh bừa theo `BTC 4H`.

---

## 2. Các nâng cấp đã vá trong `v2.9.8` (Đã đóng gói bộ cài)

1. **Xác minh tin tức sốc qua Gemini API** ([market_sentiment_news_guardian.py](file:///d:/TOOL%20DUNG%20CODE/bottradecrypto/services/market_sentiment_news_guardian.py)): Lọc bỏ báo động giả từ chuyển ví `@whale_alert_io` hoặc tin đồn MXH chưa kiểm chứng (`cache 1h`, fail-open với tin MXH nếu mất kết nối API).
2. **Tự mở khóa `VOLATILITY_HALT` khi hết giờ cooldown** ([market_regime_shield.py](file:///d:/TOOL%20DUNG%20CODE/bottradecrypto/risk/market_regime_shield.py)): Sửa lỗi cờ `circuit_breaker_active` bị kẹt vĩnh viễn sau khi hết `2h/4h`.
3. **Đồng bộ Bot Telegram `v2.9.8`** ([dedicated_bot.py](file:///d:/TOOL%20DUNG%20CODE/bottradecrypto/telegram/dedicated_bot.py)): `/scan` quét cả `Hybrid + Donchian20 4H` và hiển thị banner cảnh báo nếu bot đang `HALT`; `/status` hiển thị trạng thái cổng vào lệnh.

---

## 3. Các phương pháp THẬT đã tìm ra & kiểm chứng 5 năm (`0` lookahead, `0.20% RT`)

Sau khi sàng lọc hơn **400+ cấu hình** trên nhiều họ chiến lược (loại bỏ `Order-Flow OFI` `PF 0.69–0.97`, `Short-Term Reversal` `PF 0.87–0.99`, `Residual Momentum` `PF <= 1.07`, `BTC Lead-Lag` rớt OOS `PF 0.86`), **4 phương pháp thật** sau vượt qua cả In-Sample (`2021-12 → 2024-06`) lẫn Out-of-Sample (`2024-07 → 2026-12`):

| Phương pháp thật (Vốn `$5,000`) | Lệnh (`N`) | PF (IS / OOS) | Lãi ròng 5Y | MaxDD (MTM) | Script kiểm định |
| :--- | :---: | :---: | :---: | :---: | :--- |
| **1. `Keltner 4H (m=2.5, trail=4.5, tv=0.60)` — Đóng nến 4H** | `1,978` | `1.58 / 1.32` *(+Funding)* | **`+$11,750`** *(FIX + Funding `0.03%/d`)* | `21.1%` (`35.0%` OOS) | [keltner_4h_deep_audit.py](file:///d:/TOOL%20DUNG%20CODE/bottradecrypto/research/quant_audit_2026_12/keltner_4h_deep_audit.py) |
| **1b. `Keltner 4H` — Thoát bằng `STOP_MARKET` intrabar 1H** | `1,763` | `1.24` *(5Y)* | **`+$5,333`** *(FIX, chưa Funding)* | `24.4%` | [audit_keltner_intrabar.py](file:///d:/TOOL%20DUNG%20CODE/bottradecrypto/research/quant_audit_2026_12/audit_keltner_intrabar.py) |
| **2. `TSMOM-Top50 L/S 1D Blend[7,14,21,30]` (`tv=0.35`)** | `5,978` | `1.52 / 1.63` | **`+$6,531`** *(COMP + Funding `0.03%/d`)* | `17.6%` (`5/5` năm dương) | [tsmom_universe_deep_audit.py](file:///d:/TOOL%20DUNG%20CODE/bottradecrypto/research/quant_audit_2026_12/tsmom_universe_deep_audit.py) |
| **3. `T1.` `4H Donchian20 + Trail 3.5 ATR` (`1%=$50`, Market)** | `793` | `1.15 / 1.14` | **`+$3,212`** *(FIX)* | `31.0%` | [verify_oos_once.py](file:///d:/TOOL%20DUNG%20CODE/bottradecrypto/research/quant_audit_2026_12/verify_oos_once.py) |
| **4. `B1.` `4H Trend + Limit nông 0.25% (TTL 6h) + Trail 3.0`** | `983` | `1.34 / 1.19` | **`+$7,568`** *(FIX, chưa Funding)* | `21.8% / 34.3%` | [subagent_leadlag_limit.py](file:///d:/TOOL%20DUNG%20CODE/bottradecrypto/research/quant_audit_2026_12/subagent_leadlag_limit.py) |

### Quy tắc cốt lõi của Quán quân #1 (`Keltner 4H m=2.5 + Trail 4.5 ATR`)
- Chạy độc lập trên từng coin (không khóa hướng theo `BTC 4H`), vào `MARKET` đầu nến kế tiếp khi nến `4H` đóng vượt `EMA20 ± 2.5 × ATR20`.
- Thoát chính theo **đóng nến `4H`** vượt `peak - 4.5 × ATR20` (nên đặt SL sàn dự phòng xa ~`6.5–7 × ATR` phòng sập mạng/flash crash).
- Co giãn quy mô theo biến động (`tv = 0.60 – 0.90`, trần tổng đòn bẩy `1.25x – 1.75x`), tối ưu cho vốn `$3,000 – $5,000+` để chia `12` slot mượt mà.


---

## 5. Kết quả nghiên cứu mở rộng cho vốn nhỏ `$100` (12/2026)

Toàn bộ script nằm tại `research/quant_audit_2026_12/` (`research_100usd*.py`, `report_*.py`), kiểm định với `minNotional = $5` (altcoin thanh khoản cao) hoặc `$20`, phí `0.20% RT` + Funding `0.03%/ngày` (hoặc `fr_event` thực tế):

### A. Các phương pháp ĐẠT chuẩn (không cháy qua 2021–2026)
1. **`TSMOM8 [7,14,21,30]` (`s=6, tv=0.8, cap=3.5x`)** — *Bền vững nhất khi bắt đầu `$100` trong cả giai đoạn khó `2025-01 → 2026-12`*:
   - **5Y (`2021-12 → 2026-12`):** `N=1238`, `PF=1.26`, **`$100 → $351.41 (+2.14%/tháng)`**, `MaxDD=45.4%`.
   - **Giai đoạn mới (`2025-01 → 2026-12`, 23 tháng):** **`$100 → $148.85 (+48.85%)`**, thắng `346/699` ngày (`49.5%`), **`58` ngày ăn `>= +$3`**, ngày cao nhất `+$15.04`, trung bình `+$0.07/ngày`.
2. **`QUANTUM-D` (`Top-100 Selective TSMOM + ER_4H + Anti-Crowding fr_z<2.2 + BTC Vol Shield`, `s=10, tv=0.9`)**:
   - **5Y (`2021-12 → 2026-11`):** `N=2613`, `PF=1.22`, **`$100 → $880.78 (+3.70%/tháng)`**, `MaxDD=53.4%` (`IS PF=1.40`, `OOS 24-07→26-11 PF=1.19`).
   - **Lưu ý thực tế:** Khởi điểm `$100` ngay đầu `2025-01` (không có sóng cuối 2024 đỡ) bị tụt về `$55.47` rồi kẹt `minNotional $5` khi chia 10 slot.
3. **`KC4H (m=2.5, tr=4.5, s=2, r=3%)`** (`minNotional $20`): `5Y $100 → $280.02 (+1.75%/tháng)`, `PF=1.17`, `MaxDD=47.7%`, nhưng giai đoạn `2025–2026` đi ngang (`$100 → $95.72`).

### B. Các phương pháp ĐÃ TEST nhưng THẤT BẠI / CHÁY trên `$100`
- **Futures Grid Bot (`SOL/XRP/DOGE`, `15m 2025–2026`, dù chỉ `0.02%` phí Maker):** `9/9` cấu hình cháy sạch (`$0.00`, `MaxDD 90–95%`).
- **`15m` Pullback (`1H EMA50/200 + 15m EMA20`), `15m` VolComp 8h, `15m` RSI(2), `Asian Range Sweep / Breakout` (`2025–2026`):** `PF 0.42–0.85`, cháy về `$9.40–$9.99` (`MaxDD 90–93%`).
- **`1H` VolComp Breakout, `1H` RSI(2), `1H` StatArb Pairs, `Donchian 4H`, `Bollinger 4H`, `SuperTrend 4H (3.0–3.5)`, `Cross-Sectional Momentum`:** `PF 0.44–1.06`, lỗ hoặc cháy.
- **`AI-Impulse Leader` (Top-2 24h leader + BTC align + Maker 0.3% + TP1 + BE):** Có `45–83` ngày ăn `>= +$3`, nhưng tổng kết vẫn lỗ (`PF 0.81–0.92`, `$10.58–$14.89`) do cắt cụt lệnh thắng và dính SL khi đảo chiều.
