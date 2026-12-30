# KẾ HOẠCH HỆ THỐNG "PUMP-SHORT RADAR"

**Phiên bản:** 1.2 (cập nhật 30/12/2026: rate-limit gateway/retry-after + `api_state`, quy tắc script ad-hoc; lớp phân tích đa sàn & AI sau tín hiệu; giữ nguyên triết lý lõi)  
**Ngày:** 26/12/2026 (cập nhật lần cuối 30/12/2026)  
**Phạm vi:** Binance USDⓈ-M Perpetual (futures)  
**Mục tiêu:** Tự động lọc coin nhỏ ($1M–$500M market cap), phát hiện tín hiệu bơm giá ngắn hạn bằng sức mua + biến động giá, báo qua Telegram, đồng thời **paper trade short** để đo xem sau tín hiệu bơm thì coin có xả hay bay tiếp. **Chỉ nhắm cú bơm/xả mạnh trong khung 30 phút – 2 giờ** (chân bơm ≤ 120 phút); bỏ qua sóng grind kéo dài nhiều giờ đến nhiều ngày.  
**Nguồn dữ liệu:** **Tín hiệu, universe, alert, outcome, paper = 100% Binance** — REST/WS công khai của Binance Futures (`fapi`, không cần API key) + dữ liệu token/supply trên Binance web (BAPI Alpha token list + asset products, không cần key). **Không dùng nguồn ngoài cho các phần này.** Dữ liệu đa sàn/DEX/aggregator chỉ dùng ở **lớp làm giàu & phân tích sau tín hiệu** (§16), không tham gia điều kiện tín hiệu/alert/outcome/paper.  
**Trạng thái:** Paper only — không đặt lệnh thật. API key Binance nếu dùng chỉ là **read-only** (đã tắt giao dịch/chuyển/rút tiền), phục vụ module tùy chọn xem vị thế thật; radar không cần key.

> **Miễn trừ:** Tài liệu là kế hoạch kỹ thuật, không phải lời khuyên đầu tư. Thị trường coin futures vốn hóa nhỏ bị thao túng mạnh, trượt giá lớn, có thể bị squeeze. Mọi tham số đều có thể chỉnh; chỉ coi kết quả paper là dữ liệu tham khảo trước khi tự quyết định giao dịch thật với vốn rất nhỏ.

---

## MỤC LỤC

0. Tóm tắt điều hành
1. Mục tiêu, phạm vi và nguyên tắc
2. Bối cảnh & bài học từ dữ liệu đã có
3. Kiến trúc tổng thể
4. Nguồn dữ liệu & tối ưu REST/WebSocket
5. Tín hiệu bơm giá & Telegram
6. Theo dõi kết quả sau tín hiệu (xả hay bay tiếp)
7. Paper trading short
8. Web dashboard & API
9. Cơ sở dữ liệu MySQL
10. Cấu hình tham số
11. Docker, triển khai & vận hành
12. Kế hoạch triển khai, kiểm thử, nghiệm thu
13. Đánh giá sau 2–4 tuần chạy paper
14. Rủi ro, giới hạn & việc cần chuẩn bị
15. Phụ lục
16. Phân tích đa sàn & AI sau tín hiệu (enrichment, không ảnh hưởng alert)

---

## 0. TÓM TẮT ĐIỀU HÀNH

**Sản phẩm:** 1 web nội bộ + 1 bot Telegram + 1 container app + 1 container MySQL, chạy bằng `docker compose up -d`.

**Luồng hoạt động:**
1. Lọc universe **100% từ Binance**: `exchangeInfo` (perpetual USDT, `underlyingType=COIN`, `TRADING`) + `ticker/24hr`; market cap lấy từ **nguồn Binance** (Alpha token list + circulating supply trên Binance web) × giá Binance (spot/Alpha; fallback mark futures đã chia hệ số hợp đồng 1000/1M…) — **không dùng CoinGecko**.
2. Thu thập: 1 WebSocket Binance lấy mark price/index/funding toàn thị trường (~1s/lần) + REST poll nến 1m cho các coin trong universe theo 3 tầng COLD/WARM/HOT, giới hạn ngân sách rate limit.
3. Phát hiện **PUMP ngắn (leg ≤ 120 phút)**: nến 1m vừa đóng thỏa đồng thời: giá +≥4% trong 5m, KL 5m ≥10× nền 60 phút, taker-buy 5m ≥65% **và chân bơm hiện tại bắt đầu ≤120 phút trước** (leg mới, không báo lại cùng đợt; cooldown cứng 120 phút). "30'–2h" là khung diễn ra pha bơm→xả cần quan sát, **không phải cận dưới của leg** (leg ngắn như RECALL 23' vẫn được bắt).
4. Gửi **Telegram** ngay khi có tín hiệu (kèm score, KL, taker-buy, market cap, funding, link web/Binance). `trigger_time` = thời điểm **đóng nến** kích hoạt (không phải mở nến).
5. Tự ghi nhận diễn biến **đúng 120 phút kể từ `trigger_time`** (chỉ dùng các nến **sau** nến tín hiệu): đỉnh, đáy, drawdown, thời gian xả → gắn nhãn `XA` / `BAY_TIEP` / `VUA_LEN_VUA_XA` / `DI_NGANG`. Không theo dõi sau 2h; cú xả xảy ra sau 2h không được tính là XA.
6. **Paper short** chạy song song 2 chiến lược trên mỗi tín hiệu: **A – vào ngay** và **B – chờ xả xác nhận**. Không DCA, có stop, TP, timeout 60 phút (B còn bị chặn cứng ở `trigger_time + 120'`), trừ phí + slippage + funding; slippage tính **một lần** qua giá khớp hiệu dụng. Không đặt lệnh thật.
7. Web dashboard realtime + trang Signals/Paper/Stats để xem lịch sử, tỷ lệ xả, hiệu quả từng chiến lược và lọc theo khung giờ, market cap, sức mua, KL…

**Không làm:** backtest engine, ML/AI cho tín hiệu, đặt lệnh thật, DCA/gồng lỗ, orderbook L2, đa sàn cho tín hiệu/outcome/paper. *(Ngoại lệ duy nhất: lớp enrichment đa sàn + phân tích AI **sau** tín hiệu ở §16, chỉ để xem/tổng quan, không đổi alert.)*

**Rate limit (cập nhật 30/12/2026):** mọi request REST Binance (kể cả script quét tay/backfill/notebook) phải đi qua **một Gateway/RateLimiter dùng chung**; `429`/`418` đọc `retry-after`, ghi `blocked_until` vào `api_state` (DB dùng chung mọi process), **dừng toàn bộ REST (`fapi`) tới hết hạn**, không retry ngay; sau ban chạy 50% ngân sách trong 10 phút (§4.5, §4.8). Alert vẫn chỉ dùng dữ liệu Binance; phần phân tích mở rộng không được làm chậm hay chặn alert.

**Thời gian dự kiến:** 5–7 ngày công để có v1 chạy ổn định, sau đó chạy paper tối thiểu 3–4 tuần trước khi kết luận. Lớp enrichment đa sàn/AI (§16) làm ở phase P6 sau khi v1 ổn định (hoặc song song P4 nếu có thời gian).

**Một câu chốt:** Hệ thống không cố "bắt đỉnh"; nó làm 3 việc: (1) **lọc nhanh** để bạn không phải ngồi canh, (2) **báo pump kịp thời** để bạn tự canh xả, (3) **đo khách quan** sau tín hiệu bơm thì coin xả hay bay tiếp, và chiến lược short máy móc có sống được sau phí/slippage không.

---

## 1. MỤC TIÊU, PHẠM VI VÀ NGUYÊN TẮC

### 1.1 Mục tiêu
- **G1:** Web realtime theo dõi giá, %, KL, taker-buy, funding, basis, market cap của các coin futures có market cap 1M–500M USD.
- **G2:** Telegram chỉ báo những coin đang có tín hiệu bơm giá ngắn hạn (leg ≤120', khung bơm→xả cần quan sát ≤2h; sức mua + biến động giá) — không spam, mỗi đợt 1 alert, cooldown cứng 120'. **Không bắt sóng grind nhiều giờ/1 ngày.**
- **G3:** Ghi lịch sử nến 1m + tín hiệu + kết quả sau tín hiệu + paper trade để phân tích về sau.
- **G4:** Chạy gọn trong 1 môi trường Docker (app + MySQL), 1 lệnh bật, tự phục hồi khi restart/mất mạng.
- **G5:** Tối ưu REST/WebSocket để không bị rate limit (429/418) và chịu được 200–300 coin cùng lúc.

### 1.2 Không nằm trong phạm vi (v1)
- Không đặt lệnh thật. API key Binance **chỉ tùy chọn read-only** (tắt giao dịch/chuyển/rút tiền, IP whitelist) để hiển thị vị thế/số dư/fill thật; radar chạy hoàn toàn bằng dữ liệu công khai, **không bắt buộc key**.
- **Tín hiệu/universe/alert/outcome/paper: 100% Binance.** Không dùng CoinGecko/CoinMarketCap hay nguồn ngoài cho các phần này. Ngoại lệ có kiểm soát: **lớp enrichment sau tín hiệu** (§16) được phép gọi API đa sàn/DEX/aggregator để hiển thị và phân tích rủi ro, nhưng không được thay đổi điều kiện phát tín hiệu, alert, paper hay outcome; mọi dữ liệu ngoài phải ghi nguồn + thời điểm lấy + trạng thái stale/missing.
- Không backtest trên dữ liệu quá khứ; chỉ forward-test/paper từ ngày deploy (có warmup 4 giờ nến).
- Không dùng ML/AI cho tín hiệu/alert/paper/outcome. AI chỉ là lớp **diễn giải/phân tích rủi ro sau tín hiệu** (tùy chọn, tắt mặc định, §16), không tự đặt lệnh.
- Không phân tích sâu orderbook L2, thanh lý, mạng xã hội trong v1.
- Không DCA, không nhồi lệnh, không gồng lỗ, không martingale.
- Không hỗ trợ sàn khác Binance USDⓈ-M; không giao dịch coin vốn hóa >500M hoặc <1M (trừ danh sách thủ công).
- **Không bắt sóng tăng/giảm kéo dài nhiều giờ–nhiều ngày (grind)**; không theo dõi hay tính kết quả sau 120 phút kể từ tín hiệu.

### 1.3 Nguyên tắc thiết kế
- **Đơn giản trước:** 1 process Python (FastAPI + asyncio tasks), 1 MySQL, 0 Redis, 0 message queue rời; giao tiếp nội bộ qua DB + in-memory.
- **Tất định & không repaint:** Tín hiệu chỉ tính trên **nến 1m đã đóng**; `trigger_time` = close time của nến kích hoạt; entry paper tại giá tham chiếu là close nến kích hoạt, giá khớp hiệu dụng trừ slippage (đơn giản, tái lập được). Mọi mốc thời gian trong DB là **thời điểm đóng nến** trừ khi ghi rõ là `open_time`.
- **Idempotent:** Khóa unique `(symbol, trigger_time)` cho signal, `(signal_id, strategy)` cho paper trade; restart không bắn trùng alert, không mở trùng lệnh.
- **An toàn:** Không auto-trade; web có basic auth; MySQL không mở ra ngoài; secrets trong `.env`.
- **Tiết kiệm tài nguyên & một cửa REST:** WS cho dữ liệu toàn thị trường; REST chỉ poll phần cần thiết; **mọi request `fapi` (poller, backfill, retry, account, script ad-hoc/notebook) đi qua một Gateway/RateLimiter duy nhất**; trạng thái bị ban (`api_state.blocked_until`) lưu DB dùng chung, kiểm tra trước mỗi request.
- **Một chiều & không ảnh hưởng alert:** dữ liệu ngoài (§16) chỉ chảy vào bảng enrichment/UI/AI sau khi signal đã được tạo từ Binance; lỗi/timeout nguồn ngoài không bao giờ chặn, trễ hay sửa alert/paper/outcome.

---

## 2. BỐI CẢNH & BÀI HỌC TỪ DỮ LIỆU ĐÃ CÓ

### 2.1 5 cú pump-xả đã soi ngày 25–26/12/2026 (giờ VN)
| Cú | Đẩy | Xả từ đỉnh | Taker-buy: khởi động → đỉnh → lúc xả | OI hợp đồng trước → đỉnh |
|---|---|---|---|---|
| COLLECT 09:30 26/12 | +13.1%, $2.19M (41.5× nền), 65 phút | −6.0% | 72% → 43% → 35–41% | +6% |
| COLLECT 16:45 26/12 | +6.8%, $1.95M (6.7× nền), 29 phút | −8.7% | 66% → 55% → 36–37% | +5% (bị xả hết trong 45') |
| ID 17:30 26/12 | +24.3%, $16.36M (146× nền), 77 phút | −8.8% | 81% → 49% → 41–43% | +110% (18:30) → +207% (18:45) |
| RECALL 22:00 25/12 | +17.3%, $1.81M (104× nền), 23 phút | −10.4% | 81% → 53% → 35% | +53% |
| HANA 17:30 26/12 | +9.6%, $1.08M (1.7× nền), 62 phút | −6.2% | 81% → 52% → 26% | +3% |

**Điểm chung rút ra:**
- Nền thanh khoản rất mỏng: OI trước cú $0.9M–$9M; KL nền 1 giờ chỉ $50–90k.
- Khởi động bằng lệnh mua chủ động (taker-buy 65–81%) làm giá nhảy bậc thang; kết thúc bằng 1–3 nến 1m blow-off với KL lớn nhất ngày.
- Tại đỉnh: taker-buy tụt về 43–55% (phân phối), số lệnh/khối lượng tăng vọt; OI chững lại hoặc giảm sau đỉnh.
- Xả −6% đến −10% từ đỉnh, thường về quanh nền, kéo dài 14–61 phút; KL xả thường ≥ KL đẩy.
- Sau xả: funding chuyển âm, perp discount → short đông → dễ bật lại (ID bật +8%; RECALL hôm sau vượt lại đỉnh cũ).
- **ID là bẫy đặc biệt:** spot dẫn +40%, perp discount −5% đến −12%, funding −0.81% → −2%. Short perp kiểu "giá cao rồi" là thua kép.

### 2.2 Bài học từ nghiên cứu trong repo `pump-dump-backtest/`
- 5m pump episodes (1h tăng ≥15%, vol ≥10× median) rất hay có dump tính từ đỉnh ex-post: 69% giảm ≥10% trong 1h; nhưng **40.3% vẫn tạo đỉnh mới trong 4h** và 54.8% trong 24h.
- Short cơ học ngay sau pump có kỳ vọng **âm** sau phí (−0.216R, win 36.9%, n=761). Chờ xác nhận cải thiện +0.205R nhưng chưa đủ dương. Nhóm thanh khoản thấp (qv24 ≤ 20M) và pump 20–60% là vùng duy nhất gần hòa/dương nhẹ nhưng chưa có ý nghĩa thống kê.
- Các yếu tố đi với dump sâu hơn: biên độ pump lớn, thời gian pump ngắn, taker-buy yếu, funding dương nhẹ, qv24 cao; còn pump kéo dài (grind) thường không xả đẹp.
- Funding âm sâu lúc vào lệnh là bẫy (avgR −0.556R).

**Hệ quả cho thiết kế:**
1. Hệ thống **không hứa có edge tự động**; mục tiêu là (a) báo sớm để bạn tự canh xả theo kinh nghiệm, (b) đo lường trung thực xem quy tắc máy móc có lãi không.
2. Tín hiệu báo **lúc bắt đầu/đang bơm** (đúng nhu cầu "báo để vào canh"), không phải tín hiệu short.
3. Paper chạy song song **A (vào ngay)** và **B (chờ xả xác nhận)** để so sánh; mặc định không short khi funding âm sâu/perp discount lớn — chỉ gắn cờ cảnh báo trên UI/Telegram.
4. Phải trừ phí + slippage thực tế (mặc định 0.05% phí + 0.10% slippage mỗi chiều ≈ 0.30%/vòng) và có bảng độ nhạy slippage. Slippage được đưa vào giá khớp hiệu dụng (entry thấp hơn, exit cao hơn cho short) — **không cộng thêm lần nữa vào cost_pct**.
5. **Chỉ bắt cú bơm/xả mạnh, leg ≤ 120':** `leg_duration_min ≤ 120` lúc phát tín hiệu + outcome 120' + paper hard timeout 120' từ `trigger_time` (close nến tín hiệu); loại bơm grind >120' (đúng với dữ liệu: pump kéo dài thường không xả đẹp).

---

## 3. KIẾN TRÚC TỔNG THỂ

### 3.1 Sơ đồ luồng

```
 Binance USDⓈ-M                       VPS / Docker host
┌──────────────────────┐   WS (1 kết nối)      ┌─────────────────────────────────────────┐
│ !markPrice@arr@1s    │◄──────────────────────│                                         │
│  (mark, index, fr)   │                       │  app container (1 process Python)        │
│ @aggTrade (hot,≤20)  │◄──────────────────────│  ┌────────────────────────────────────┐  │
└──────────────────────┘                       │  │ FastAPI (UI + REST API + WS UI)    │  │
┌──────────────────────┐  REST (token bucket)  │  ├────────────────────────────────────┤  │
│ exchangeInfo         │◄──────────────────────│  │ Universe / MarketCap (Binance)     │  │
│ ticker/24hr          │                       │  │ Kline Poller (COLD/WARM/HOT)       │  │
│ klines 1m (limit≤3)  │──────────────────────►│  │ Signal Engine (pump detection)     │  │
│ premiumIndex (dự phòng)                     │  │ Outcome Tracker (120m)             │  │
└──────────────────────┘                       │  │ Paper Engine (A_immediate, B_confirm)│ │
┌──────────────────────┐                       │  │ Telegram Outbox Worker             │  │
│ Binance web BAPI     │◄──────────────────────│  │ Daily Digest · My Account (opt.)   │  │
│ Alpha list + spot cs │   cache 1–3h          │  │ (read-only key, tắt mặc định)      │  │
└──────────────────────┘  không cần key        │  └────────────────────────────────────┘  │
                                               │               │                          │
        Telegram Bot API  ◄────────────────────┤               ▼                          │
                                               │        ┌──────────────┐                  │
        Browser (PC/phone) ◄── HTTP/WS ────────┤        │  MySQL 8.4   │                  │
                                               │        │  (volume)    │                  │
                                               │        └──────────────┘                  │
                                               └─────────────────────────────────────────┘
```

### 3.2 Công nghệ chọn

| Thành phần | Lựa chọn | Lý do |
|---|---|---|
| Ngôn ngữ | Python 3.12 | Hệ sinh thái, dễ viết asyncio, phù hợp phân tích dữ liệu sau này |
| Web/API | FastAPI + Uvicorn | 1 process vừa serve UI vừa chạy background tasks (lifespan) |
| HTTP client | httpx (async) | Gọn, timeout/retry dễ |
| WebSocket | websockets | Ổn định, dễ reconnect, ít phụ thuộc |
| ORM/DB | SQLAlchemy 2 async + aiomysql | Rõ ràng, dễ query thống kê |
| Scheduler | asyncio tasks + vòng lặp riêng | Không cần Celery/Redis cho 1 worker |
| Frontend | Jinja2 + vanilla JS + TradingView Lightweight Charts | Không cần build Node; 1 file JS; biểu đồ mượt |
| DB | MySQL 8.4 LTS | Yêu cầu của bạn; đủ cho 30–60 ngày nến 1m |
| Notify | Telegram Bot API qua HTTP | Đơn giản; không cần thư viện nặng |
| Enrichment đa sàn (§16) | Adapter HTTP riêng (CoinPaprika, DexScreener, tùy chọn CoinGecko/CMC/CryptoCompare) + cache DB | Không đụng luồng Binance; provider có thể thay đổi; free tier trước |
| Phân tích AI (§16, tùy chọn) | HTTP client tới **OpenCode Go** (`https://opencode.ai/inference/go/openai/v1/chat/completions`) hoặc rule-based risk score | Chỉ diễn giải sau tín hiệu; không ra quyết định alert/giao dịch |
| Deploy | Docker Compose (app + mysql) | 1 lệnh chạy, cùng network |

**Quy ước thời gian:** Tất cả thời gian lưu DB là **epoch milliseconds UTC** (BIGINT). Hiển thị web/Telegram theo **giờ Việt Nam (UTC+7)**. Container để TZ=UTC, đổi giờ ở tầng hiển thị/format.
- Nến 1m `t` được định danh bằng `open_time`; nến đóng tại `close_time = open_time + 60.000 ms`.
- `trigger_time` (và `opened_at`, `peak_at`, `trough_at`, `closed_at`) là **thời điểm đóng nến**. Nến kích hoạt có `open_time = trigger_time − 60.000`.
- Các nến **sau tín hiệu** là các nến có `close_time` trong khoảng `(trigger_time, trigger_time + 120 phút]`, tức `open_time` từ `t+1` đến `t+120`; **không dùng high/low của chính nến kích hoạt** để đo outcome.

**Quy ước đơn vị:** Tầng tính toán dùng tỷ lệ thập phân (`chg_5m = 0.04`, `taker_buy_5m = 0.65`, `funding_rate = −0.002`). Config/env ghi theo đơn vị người đọc (`SIG_CHG_5M_MIN_PCT=4.0` nghĩa 4%, `FLAG_FUNDING_NEG=-0.2` nghĩa −0.2%). Trong DB, mọi cột có hậu tố `_pct` lưu **điểm phần trăm** (4.25 = +4.25%); các cột `taker_buy_*`, `vol_ratio_*`, `funding_rate` lưu tỷ lệ thập phân. Chuyển đổi đúng một lần ở ranh giới (đọc config / ghi DB), không trộn hai đơn vị trong cùng công thức.

### 3.3 Các task nền trong process `app` (chạy song song)
1. `ws_markprice` — kết nối WS `!markPrice@arr@1s`, cập nhật RAM `live[symbol] = {mark, index, funding, nextFunding, ts}`; tự reconnect.
2. `ws_hot` (tùy chọn nâng cấp) — subscribe/unsubscribe `@aggTrade` cho tối đa 20 symbol HOT trên cùng/1 kết nối khác.
3. `universe_refresh` — mỗi 60 giây: `ticker/24hr` all-market (1 request), cập nhật qv24/giá 24h; đánh giá lại membership theo mcap cache + qv24 và hysteresis (membership chỉ đổi sau đủ điều kiện/streak, không đổi mỗi giây).
4. `mcap_refresh` — mỗi 1–3 giờ: gọi 2 nguồn Binance web (Alpha token list + asset products lấy circulating supply) → tính market cap (có xử lý hệ số hợp đồng 1000/1M); map symbol còn thiếu; lưu `mcap_price_source`. Membership/hysteresis 1M–500M do `universe_refresh` quyết định dựa trên mcap này. Lỗi → dùng cache cũ (supply đã lưu trong `symbols`/`coin_mapping`).
5. `poller` — bộ lập lịch kline theo tầng, token-bucket weight; ghi nến 1m vào DB; khi có nến mới đóng → gọi signal engine → outcome/paper engine. Backfill lịch sử **không bao giờ** phát tín hiệu/alert.
6. `outcome_evaluator` — mỗi nến mới của các symbol có signal PENDING: chỉ dùng các nến sau nến tín hiệu tới `trigger_time + 120'`; chốt `DONE` khi đủ dữ liệu (hết horizon + buffer 2'), hoặc `INCOMPLETE` nếu sau 240' kể từ `trigger_time` vẫn thiếu nến (không kéo dài horizon).
7. `paper_engine` — cập nhật các trade OPEN/ARMED theo nến 1m; tạo trade cho signal mới; đóng khi chạm stop/TP/timeout. Symbol đang ARMED (B) hoặc OPEN (A/B) luôn được xếp tối thiểu tầng HOT để không bỏ lỡ nến xác nhận/stop.
8. `telegram_outbox` — gửi tuần tự các message PENDING còn hạn (`expires_at`) trong bảng `notifications`, retry/backoff, giới hạn 1 msg/s; message hết hạn bị đánh dấu `EXPIRED` thay vì gửi muộn.
9. `housekeeping` — xóa nến cũ, tổng hợp daily digest (tùy chọn), log health.
10. `account_sync` (tùy chọn, tắt mặc định) — nếu bật và có `BINANCE_API_KEY` read-only: mỗi 15–30 giây gọi **duy nhất các endpoint GET tài khoản** (số dư, vị thế, lệnh mở, fill) để hiển thị lên web; không bao giờ gọi endpoint đặt/hủy lệnh hay chuyển tiền. Request tài khoản cũng đi qua **cùng RateLimiter** và trừ vào ngân sách weight/phút.
11. `signal_context` (§16) — **chỉ chạy cho coin đã có signal** (hoặc vừa đạt điều kiện signal): gọi adapter dữ liệu đa sàn/DEX để lấy cơ cấu volume theo sàn, thanh khoản, thông tin token; lưu snapshot + nguồn + thời điểm; chạy nền, timeout, cache, **không chặn** tín hiệu/Telegram/paper/outcome.
12. `analysis_worker` (§16, tùy chọn — code mặc định tắt `ENABLE_AI_ANALYSIS=false`; `.env` local của chủ dự án đang bật `true` dùng OpenCode Go) — sau khi có snapshot external + metrics Binance của signal, tạo bản phân tích rủi ro có cấu trúc (risk tier, lý do, missing data) và lưu `signal_analysis`; AI chỉ diễn giải, không sửa alert/paper.

> **Quan trọng:** Chỉ chạy **1 replica** app. Restart giữa chừng: khi khởi động lại, đọc các bảng `signals`, `paper_trades`, `collector_state`, `notifications`, `api_state` để tiếp tục đúng trạng thái (kể cả đang bị `blocked_until` thì tiếp tục chờ, không gửi REST sớm). Reconcile nến bị lỡ bằng REST cho symbol đang ARMED/OPEN trade: **replay đúng thứ tự** các nến để đóng trade đang OPEN; nhưng **không retroactively mở** trade/signal mới hay xác nhận B cho các nến đã lỡ trong lúc downtime (xem 4.5).

---

## 4. NGUỒN DỮ LIỆU & TỐI ƯU REST/WEBSOCKET

### 4.1 Universe & market cap: phần lõi lấy từ Binance

**Nguyên tắc:** universe, market cap, tín hiệu, alert, paper, outcome chỉ dùng Binance:
- **Dữ liệu thị trường chính thức (public, không cần API key):** Binance Futures `fapi` cho danh sách perp, giá, KL, nến, funding, basis, OI.
- **Dữ liệu token/supply trên chính website Binance (BAPI công khai của Binance, không cần key, không phải API chính thức có SLA):** dùng để gắn circulating supply / market cap cho coin Binance Futures đang niêm yết.
- *(v1.2, chỉ enrichment §16)* API đa sàn/DEX/aggregator bên ngoài **không tham gia** bước lọc universe/mcap/alert này.

**Bước 1 — Lọc universe từ Binance Futures (chính thức):**
- `GET /fapi/v1/exchangeInfo` → chỉ lấy symbol thỏa: `contractType=PERPETUAL`, `quoteAsset=USDT`, `marginAsset=USDT`, `status=TRADING`, **`underlyingType=COIN`**. Đối chiếu 26/12/2026: 517 cặp khớp 4 điều kiện đầu, trong đó 515 `COIN` và 2 `INDEX` (`BTCDOMUSDT`, `ALLUSDT`) — loại chỉ số tổng hợp vì không có circulating supply/market cap của một token.
- `GET /fapi/v1/ticker/24hr` (all-market, 60 giây/lần) → lấy `quoteVolume` (qv24), `priceChangePercent`, `lastPrice`.
- Lọc tiếp theo dữ liệu Binance (tùy chọn): `qv24_usd ≥ MIN_QV24_USD` (mặc định 1 triệu USD) để bỏ coin chết; có thể lọc thêm `onboardDate` nếu chỉ muốn coin mới.

**Bước 2 — Gắn circulating supply / market cap từ 2 nguồn Binance web (không cần key):**
1. **Binance Alpha token list** — `GET https://www.binance.com/bapi/defi/v1/public/wallet-direct/buw/wallet/cex/alpha/all/token/list` (690 token tại thời điểm khảo sát; public, không cần key). Mỗi token có `symbol`, `name`, `chainId`, `contractAddress`, `circulatingSupply`, `totalSupply`, `marketCap`, `price`, `offline`, `fullyDelisted`, `listingCex`… → dùng cho token futures-only/Alpha như **COLLECT, RECALL, HANA** (cả 3 đều có trong list này tại thời điểm khảo sát). Lọc bỏ bản `offline=true`/`fullyDelisted=true`; nếu trùng symbol khác chain → ưu tiên bản `listingCex=true`/khớp tên, còn nghi vấn ghi vào bảng map tay.
2. **Binance spot asset products** — `GET https://www.binance.com/bapi/asset/v2/public/asset-service/product/get-products?includeEtf=true` (public, không cần key; khảo sát 26/12/2026: 541 sản phẩm USDT `TRADING`, 536 có `cs`). Với các cặp spot USDT `status=TRADING` có trường `cs` (circulating supply) → dùng cho coin đã list spot (ví dụ **ID / SPACE ID**: `cs ≈ 1.613B`; spot `c` ≈ giá token). Dùng luôn giá spot/Alpha để tính mcap thay vì mark futures (mark có thể lệch vì perp discount/premium).
- **Chuẩn hóa baseAsset — KHÔNG cắt số mù mò:** chỉ map các tiền tố hệ số hợp đồng đã biết và đối chiếu lại bằng tỷ lệ giá spot/futures (hoặc giá Alpha/futures):
  - `1000… → hệ số 1000` (1000PEPE, 1000SHIB, 1000BONK, 1000XEC, 1000FLOKI, 1000LUNC, 1000SATS, 1000RATS, 1000CAT, 1000CHEEMS…)
  - `1M…` / `1000000… → hệ số 1.000.000` (1MBABYDOGE, 1000000MOG…)
  - Các base bắt đầu bằng số nhưng **không phải** hệ số: `1INCH`, `0G`, `2Z`, `4` → giữ nguyên.
  - Kiểm tra tỷ lệ `mark_futures / giá_spot` (hoặc `giá_Alpha`) ≈ hệ số ± vài %; lệch nhiều → không tự map, đưa vào `coin_mapping` sửa tay. Lưu `coin_mapping` (base gốc → base chuẩn, `contract_multiplier`, nguồn/alphaId/chain) và `manual_mcap_usd`.
- **Công thức đúng:**
  - `price_per_token_usd` = giá spot Binance `c` (nếu có) → giá Alpha `price` (nếu có) → fallback `mark_price_futures / contract_multiplier`.
  - `market_cap_usd = manual_mcap_usd ?? circulating_supply × price_per_token_usd`.
  - Ví dụ: 1000PEPE có mark ≈ $0.0039 cho **1000 PEPE**; nhân thẳng với circulating supply PEPE sẽ sai **1000 lần** (≈ $1.6T thay vì ≈ $1.6B). Phải dùng giá spot PEPE hoặc chia mark cho 1000.
  - Ghi lại `mcap_price_source` (spot/alpha/mark_fallback/manual) để biết độ tin cậy.
- **Refresh mỗi 1–3 giờ** (`TOKEN_INFO_REFRESH_MIN=180`), cache vào DB (supply + nguồn nằm trong `symbols`/`coin_mapping` nên restart vẫn còn). Lỗi/timeout → dùng cache cũ + tính lại theo giá mới nếu được, không chặn alert, không gọi lại liên tục.
- **Độ phủ thực tế (khảo sát 26/12/2026, mang tính tham chiếu):** khoảng 95% cặp future USDT có supply/mcap từ 2 nguồn Binance trên (Alpha + spot). Một số mã còn thiếu (XMR, LUNA2, BRETT, KAS, AKT, DEEP, MAVIA, SONIC… và các token không có trong 2 danh sách) → gắn cờ `unknown_mcap`, hiển thị ở tab riêng, **không alert mặc định** (`ALERT_UNKNOWN_MCAP=false`); có thể nhập tay `manual_mcap_usd` hoặc dùng pool unknown bên dưới.
- **Fallback hoàn toàn Binance official** cho mã thiếu supply (tùy chọn, mặc định TẮT): dùng OI notional (`/fapi/v1/openInterest` × mark price) + `qv24` làm thước đo "độ nhỏ/thanh khoản" (đúng bản chất các cú đã soi: OI trước cú $0.9–9M). Khi `USE_OI_PROXY_FOR_UNKNOWN=true`, nhóm này vào **pool `UNKNOWN_WATCH` riêng** nếu `OI_PROXY_MIN_USD ≤ OI_notional ≤ OI_PROXY_MAX_USD` (mặc định 300k–30M) và `qv24 ≥ MIN_QV24_USD`; `market_cap_usd` vẫn NULL, `mcap_source=oi_proxy`, chỉ alert nếu thêm `ALERT_UNKNOWN_MCAP=true`. Pool này không được coi là thỏa điều kiện mcap 1–500M.

**Hai pool universe:**
- `CORE` (mặc định): `(symbol bước 1, underlyingType=COIN, TRADING)` **AND** `market_cap_usd IS NOT NULL` **AND** `1,000,000 ≤ market_cap_usd ≤ 500,000,000` **AND** `(qv24_usd ≥ MIN_QV24_USD nếu bật)`.
- `UNKNOWN_WATCH` (tùy chọn, mặc định tắt): chỉ khi `USE_OI_PROXY_FOR_UNKNOWN=true`, theo điều kiện proxy ở trên.

**Hysteresis ±20% (chỉ cho coin đã ở trong `CORE`):** coin mới vào phải thỏa ngưỡng chuẩn 1M–500M (và qv24 ≥ 1M). Coin đã ở trong chỉ bị loại khi **2 lần refresh liên tiếp** rơi ra ngoài biên rộng: `mcap < 0.8M` hoặc `mcap > 600M`, hoặc (nếu bật lọc qv24) `qv24 < 0.8 × MIN_QV24_USD`. Cần lưu `hysteresis_count`/trạng thái trong `symbols` để đếm 2 lần liên tiếp; **một "lần" = một vòng `universe_refresh` (60 giây) dùng mcap cache/qV24 mới nhất** — counter tăng khi vi phạm, reset về 0 khi thỏa lại, đủ 2 lần liên tiếp mới loại. `manual_mcap_usd` luôn được ưu tiên. Khi mcap chuyển từ known → unknown (API lỗi), giữ mcap cache cũ và đánh dấu `mcap_stale`, không loại ngay.

- Mỗi lần universe thay đổi:
  - Coin vào mới → thêm vào poller, **backfill 240 nến 1m đã đóng gần nhất** (4 giờ; xem 4.2) để tính nền & có biểu đồ (throttle dần, không bão request). Backfill **không** dùng để phát tín hiệu/alert.
  - Coin bị loại → ngừng nhận signal mới (giữ lịch sử); nếu đang có trade ARMED/OPEN hoặc outcome PENDING thì vẫn tiếp tục poll đến khi chốt/đóng (4.3); nếu coin ngừng giao dịch/delist thật → xử lý theo 4.5/14.1.
- Ngưỡng thanh khoản tối thiểu, mcap, hysteresis đều trong bảng config.

> **Lưu ý trung thực:** API **chính thức** của Binance (`fapi`/spot) **không có** trường market cap / circulating supply. Hai nguồn BAPI trên là endpoint web công khai của chính Binance (không cần key, nhưng **không phải API chính thức có cam kết SLA** — có thể đổi/thiếu bất cứ lúc nào), nên bắt buộc cache DB, map tay và cờ `unknown_mcap`. Không dùng CoinGecko hay nguồn ngoài nào khác.

### 4.2 Kế hoạch REST (Binance USDⓈ-M)

Ngân sách tham chiếu: **2.400 weight/phút/IP** cho USDⓈ-M futures. Hệ thống tự giới hạn **≤ 1.100 weight/phút (≈46%)** để dư địa cho retry/khởi động/bất ngờ. **Phân bổ cố định (v1.2, tổng luôn = 1.100):**

| Phần | Mặc định | Dùng cho |
|---|---:|---|
| `PROD_WEIGHT_BUDGET_PER_MIN` | **700** | Poll định kỳ production: COLD/WARM/HOT, `ticker/24hr`, `exchangeInfo`/`fundingInfo` amortized, account periodic — scheduler giới hạn slot để không vượt |
| `REST_RESERVE_WEIGHT_PER_MIN` | **100** | Dự phòng: retry 5xx/timeout, reconcile nến cho HOT/ARMED/OPEN, account burst, khẩn cấp; **poll định kỳ không được ăn vào** |
| `ADHOC_WEIGHT_BUDGET_PER_MIN` | **300** | Backfill warmup coin mới, script ad-hoc/nghiên cứu (`tools/scan.py`); chỉ dùng phần còn trống sau khi trừ production thực tế + reserve |
| **Tổng** (`REST_WEIGHT_BUDGET_PER_MIN`) | **1.100** | Bằng 2400 − 1300 dư địa an toàn; mọi request `fapi` (kể cả account, retry, ad-hoc) đều trừ vào đây |

Quy tắc động: `adhoc_available = clamp(1100 − 100_reserve − max(prod_used_60s, prod_committed_next_60s), 0, 300)`. Khi **tổng production thực tế + reserve đang dùng > 70% tổng ngân sách (770 weight/phút)** → tạm dừng nhận job ad-hoc mới/backfill mới (job đang chạy dừng ở batch kế tiếp), hạ WARM/COLD trước; **không hạ ARMED/OPEN**. Khi hết căng, ad-hoc tự chạy lại theo phần còn trống. Production bình thường (≤700) không bao giờ bị ad-hoc ăn vào reserve 100.

| Endpoint | Weight (tham chiếu) | Tần suất dự kiến | Cách tối ưu |
|---|---:|---|---|
| `GET /fapi/v1/exchangeInfo` | 1 | 12 giờ/lần + khi start | Cache; chỉ đọc khi cần đồng bộ symbol/precision |
| `GET /fapi/v1/ticker/24hr` (không symbol) | ~40 | 60 giây/lần | Lấy 1 lần cho toàn bộ ~500 symbol; cập nhật qv24, 24h change; không gọi lẻ từng symbol |
| `GET /fapi/v1/klines?interval=1m&limit=3` | 1 (limit <100) | Theo tầng COLD/WARM/HOT | Chỉ lấy 3 nến cuối; nến cuối là nến đang chạy — chỉ dùng hiển thị, không tính tín hiệu; upsert |
| `GET /fapi/v1/klines?interval=1m&limit=241` | 2 (limit 100–499) | Khi coin mới vào universe / reconcile sau restart | 240 nến đã đóng gần nhất + 1 nến đang chạy; **bỏ nến đang chạy**; throttle 1–2 req/s trong nền |
| `GET /fapi/v1/premiumIndex` | 1 | Hiếm (chỉ khi thiếu WS) | Đã có WS mark price (index + funding) |
| `GET /fapi/v1/fundingInfo` | 1 | Khi start + 12 giờ/lần | Lấy `fundingIntervalHours` (thực tế 26/12/2026: 4h/8h/1h khác nhau theo symbol); fallback theo `T` của WS |
| `GET /fapi/v1/openInterest` (tùy chọn phase 2) | 1 | 5 phút/lần cho HOT / proxy unknown | Không bắt buộc v1 |
| Binance web BAPI: Alpha token list | ngoài fapi | 1–3 giờ/lần | Trả `circulatingSupply`/`marketCap` cho token Alpha (COLLECT/RECALL/HANA…); cache DB; limiter riêng (1 req/lần, timeout 20s) |
| Binance web BAPI: asset products | ngoài fapi | 1–3 giờ/lần | Lấy `cs` cho coin spot (ID…); cache DB; lọc `q=USDT`, `st=TRADING` |
| `/fapi` tài khoản (tùy chọn read-only key) | tùy endpoint GET (weight nhỏ, cộng dồn đáng kể nếu nhiều call) | 15–30 giây/lần khi bật | Chỉ endpoint GET số dư/vị thế/lệnh/fill qua **cùng RateLimiter**; tắt mặc định; không dùng cho tín hiệu |

**Quy tắc vàng:** mọi request REST Binance (`fapi`, kể cả tài khoản, retry, script ad-hoc/backfill/notebook) đi qua **một RateLimiter/Gateway duy nhất** (token bucket theo weight/phút + concurrency ≤ 8) dùng chung cho poller/backfill/retry/account. Không có chỗ nào tự gọi `fetch`/`httpx`/`curl`/`requests` trực tiếp ra ngoài limiter. **P0 connectivity hiện gọi `/fapi/v1/time` bằng `httpx` riêng — khi làm P1 phải chuyển vào Gateway (hoặc bỏ qua kiểm tra REST khi đang bị ban).** Hai endpoint web BAPI Binance (khác `fapi`, không tính weight `fapi`) dùng scheduler riêng, tần suất thấp 1–3 giờ/lần, có cache/backoff. API ngoài cho enrichment (§16) dùng limiter riêng, không tính vào ngân sách `fapi`.

### 4.3 Phân tầng polling nến 1m

Mỗi symbol trong universe ở 1 trong 3 tầng:

| Tầng | Điều kiện | Chu kỳ poll REST klines(1m, limit=3) | Mục đích |
|---|---|---|---|
| **COLD** | Mặc định | **60 giây**, lệch pha ngay sau khi nến 1m đóng (giây :02–:25, chia đều theo symbol) | Đủ bắt nến mới trong ~5–25 giây sau khi đóng |
| **WARM** | Trong 15 phút gần nhất: `abs(chg_15m) ≥ 1.5%` hoặc `vol_15m ≥ 3× nền` hoặc score gần ngưỡng | **15 giây** | Cập nhật UI mượt, phát hiện sớm khi áp lực tăng |
| **HOT** | Có tín hiệu PUMP trong 30 phút gần nhất, hoặc **đang có paper trade ARMED/OPEN**, hoặc `abs(chg_5m) ≥ 3%`/`vol_5m ≥ 6× nền` | **5 giây** (hoặc dùng WS kline/aggTrade nếu bật) | Cập nhật sát nến, xác nhận B đúng nến, đóng trade đúng STOP/TP/timeout |

- Mỗi symbol thuộc **đúng một tầng** tại một thời điểm. `HOT_TTL_MIN=30` chỉ áp dụng cho HOT do tín hiệu/threshold; **trade ARMED/OPEN luôn giữ HOT** cho tới khi đóng/EXPIRED (B có thể ARMED 90' nên không thể bị rớt về COLD 60s). Symbol đang có trade ARMED/OPEN hoặc signal `outcome_status=PENDING` vẫn được tiếp tục poll tối thiểu COLD đến khi chốt xong, dù nó vừa rời universe; chỉ không nhận signal mới khi không còn thuộc universe.
- **Ước tính weight/phút (v1.2, khớp phân bổ §4.2):** ví dụ universe 300 coin: 300 COLD × 1 = 300; `ticker/24hr` 40; tối đa 30 slot WARM × 4 = 120; tối đa 18 slot HOT × 12 = 216; account/discovery ≤ 24 → **700 weight/phút** (production scheduled ≤ `PROD_WEIGHT_BUDGET_PER_MIN=700`). Cộng **reserve 100** (retry/account burst/khẩn cấp) và **ad-hoc 300** (backfill/scan) = **1.100**. Nếu universe nhỏ hơn, slot WARM/HOT được nới trong cùng trần 700. Khi tín hiệu nhiều bất thường: scheduler **giới hạn số slot WARM/HOT theo ngân sách còn lại** (ưu tiên ARMED/OPEN > HOT > WARM > COLD); **không hạ tầng của trade ARMED/OPEN** — nếu vượt 18 HOT, dùng reserve 100 trước, đồng thời hạ WARM/COLD. COLD có thể giãn lên 90–120s và tăng `limit` lên 5 (vẫn weight 1) để bắt đủ nến — không mất dữ liệu. Khi production + reserve > 770 (70% tổng) → dừng ad-hoc/backfill trước (xem §4.2).

**Tối ưu thêm:**
- Poll thường chỉ tải `limit=3`; request weight thấp nhất; không gọi `orderBook`, `aggTrades` REST.
- Backfill/khởi động dùng hàng đợi riêng, ưu tiên coin HOT, chạy nền, sleep giữa các request. Backfill lấy `limit=241` rồi bỏ nến đang chạy để có đúng 240 nến đã đóng; **không bao giờ phát tín hiệu từ nến backfill**.
- Một symbol một "in-flight" (single-flight) tránh 2 request trùng.
- Ghi DB theo lô/upsert (`INSERT ... ON DUPLICATE KEY UPDATE`); nến đã đóng thì bỏ qua nếu đã có; nến đang chạy chỉ cập nhật để hiển thị và không được dùng cho signal/outcome/paper.

### 4.4 WebSocket Binance

- **Kết nối chính (1):** `wss://fstream.binance.com/market/ws/!markPrice@arr@1s`  
  - **Bắt buộc có route `/market`** theo Binance Important WebSocket Change Notice (2026-03-06, legacy URLs ngừng hoạt động 2026-04-23): USDⓈ-M tách thành `/public` (`@bookTicker`, `@depth*`), `/market` (`!markPrice@arr@1s`, `@markPrice`, `@aggTrade`, `@kline_*`, `@ticker`, `@forceOrder`), `/private` (user data). URL root `/ws` vẫn handshake OK nhưng **chỉ push `/public`** nên stream `markPrice` im lặng không báo lỗi. `@aggTrade`/`@kline_1m` của stream HOT bên dưới cũng phải dùng `/market`.
  - Mỗi giây nhận mảng mark price của toàn bộ symbol: `s` (symbol), `p` (mark price), `i` (index price), `r` (funding rate hiện tại), `T` (next funding time).
  - Dùng cho: giá realtime trên web, `funding_rate`, `basis_pct = (p/i - 1)*100` (phát hiện perp discount/premium — cờ cảnh báo ID-style).
  - `T` là mốc funding kế tiếp của **từng symbol** (Binance hiện có nhiều lịch: 4h, 8h, 1h — không hardcode 4h). Dùng `T` + `/fapi/v1/fundingInfo` để biết mốc funding trong thời gian giữ trade; `r` tại thời điểm sát settlement là funding rate dùng cho paper (ghi lại mỗi lần qua mốc).
  - Không cần đăng ký từng symbol → tiết kiệm stream và băng thông.
- **Stream HOT (tùy chọn, ≤ 20 symbol):** `@aggTrade` (hoặc `<symbol>@kline_1m`) subscribe động qua `SUBSCRIBE`/`UNSUBSCRIBE` (giới hạn 10 message/giây, 1024 stream/kết nối). Chỉ dùng cho symbol đang pump/ARMED/OPEN trade để có áp lực mua-bán theo giây; hết HOT (và không còn ARMED/OPEN) thì unsubscribe. Nếu muốn đơn giản tuyệt đối ở v1: bỏ stream này, dùng REST 5 giây cho HOT là đủ.
- **Quản lý kết nối:**
  - Heartbeat: nếu >30–60 giây không nhận message → chủ động reconnect.
  - Reconnect exponential backoff 1s → 2 → 4 → … → tối đa 30s + jitter; reset khi thành công; log trạng thái.
  - Chủ động reconnect làm mới sau 23 giờ (Binance đóng kết nối sau 24h).
  - Lưu `last_ws_msg_at`; `/api/healthz` báo đỏ nếu quá 60 giây.
  - Parser chịu lỗi: symbol lạ bỏ qua; message thiếu field bỏ qua; không throw chết task.
- **Dữ liệu WS không ghi DB từng giây** (chỉ giữ RAM + đẩy web). DB chỉ ghi nến 1m, signals, paper trades, notifications.

### 4.5 Xử lý rate limit, lỗi (cập nhật 30/12/2026)

**Trạng thái dùng chung `api_state` (bảng DB, xem §9.2):** mọi process (app, backfill, `tools/scan.py`, notebook/CLI) phải đọc `blocked_until` trước mỗi request `fapi`; nếu DB không đọc được → **fail-closed** (không gửi request, log lỗi, health đỏ). Ghi atomic (upsert) để nhiều process không ghi đè thời hạn ban ngắn hơn thời hạn đang có (`blocked_until = max(existing, new)`).

| Tình huống | Xử lý (v1.2) |
|---|---|
| Weight production+reserve > 70% tổng ngân sách (770/phút) | Hạ tầng poll: WARM → COLD tạm, giảm tần số HOT không thuộc ARMED/OPEN; **dừng nhận job ad-hoc/backfill mới**; **không hạ ARMED/OPEN**; reserve 100 chỉ dùng retry/reconcile/account burst |
| Header `X-MBX-USED-WEIGHT-1M` | Đọc sau **mỗi** response; limiter lấy `max(weight_nội_bộ, header_server)` làm mức đã dùng trong cửa sổ phút; log khi lệch đáng kể; retry/account/ad-hoc đều tính chung |
| HTTP 429 | Đọc `Retry-After` (thiếu/sai → fallback **60s**), cộng jitter 0–`RATE_LIMIT_JITTER_SEC` (5s). **Ghi `api_state`: `blocked_until = now + wait + jitter`, `reason=429`** (dùng chung mọi process/script), dừng mọi request `fapi` mới tới hết hạn; **không retry ngay**; request đang in-flight không gửi lại; sau hạn áp dụng ramp 50% (§ dưới) |
| HTTP 418 (IP ban) | **Đọc `retry-after`** (thực tế 30/12: 1182s ≈ 19,7 phút). `wait_s = retry_after_s` nếu hợp lệ (kẹp `[1s, BAN_MAX_WAIT_MIN×60]`); nếu thiếu/sai → fallback sequence **2 → 5 → 15 → 30 phút** theo `ban_count` (lặp lại mức cuối, không giảm). Tái phạm trong 24h (`ban_count` tăng): `wait_eff_s = min(wait_s × 2^(ban_count−1), BAN_MAX_WAIT_MIN×60)`. Ghi `blocked_until = now + wait_eff_s×1000 + BAN_COOLDOWN_EXTRA_SEC×1000 + jitter` vào `api_state` (kèm `ban_count`, `last_418_at`, `last_retry_after_s`); **dừng TOÀN BỘ REST Binance (kể cả `/time`, account, ad-hoc) tới hết hạn**; không retry trong lúc ban; cảnh báo log/Telegram; **WS vẫn chạy bình thường** |
| Sau khi hết ban (429 hoặc 418) | `ramp_until = blocked_until + RESUME_RAMP_MIN` (10 phút); trong ramp chỉ dùng **`RESUME_AFTER_BAN_FACTOR × REST_WEIGHT_BUDGET_PER_MIN` = 550 weight/phút** cho toàn hệ thống; hết ramp về bình thường. Ghi `ramp_until` DB để restart/script khác vẫn thấy. Tái phạm trong 24h → tăng `ban_count` (nhân đôi thời gian chờ local); sau 24h sạch → reset `ban_count=0` |
| Request đang in-flight khi nhận 429/418 | Không hủy được request đã gửi; **không gửi retry**; mọi request đang xếp hàng phải re-check `blocked_until` ngay trước khi gửi; giảm concurrency về 1 sau ban cho tới hết ramp |
| HTTP 5xx / timeout | Retry tối đa 3 lần backoff (0.5s, 1.5s, 4s) + jitter, mỗi retry vẫn qua limiter và check `blocked_until`; hết lượt → bỏ qua lượt, log job lỗi |
| Binance web BAPI 429/5xx/timeout | Limiter riêng (không tính weight `fapi`), backoff, dùng cache cũ (tối đa 24h); không ảnh hưởng alert; log cảnh báo nếu cache > 24h |
| API ngoài enrichment (§16) 429/5xx/timeout | Limiter riêng theo provider; timeout ngắn; dùng snapshot cache còn hạn; lỗi → `missing_data`, **không ảnh hưởng alert/paper** |
| Mất mạng tổng | Các task tự retry (qua limiter); khi có mạng lại, reconcile nến còn thiếu cho symbol HOT/ARMED/OPEN (quy tắc dưới đây) |

**Nguyên tắc cứng:**
- `429`/`418` **không bao giờ retry ngay**; tôn trọng `Retry-After`/`retry-after` (chấp nhận số giây; nếu HTTP-date thì quy đổi; kẹp trong `[1s, BAN_MAX_WAIT_MIN×60]`).
- **Không gọi `fapi` (kể cả `/fapi/v1/time`) khi `blocked_until` còn hiệu lực**; dùng đồng hồ local/NTP. `/api/connectivity` và background connectivity phải đi qua Gateway hoặc bỏ qua kiểm tra REST khi đang ban (chỉ báo `blocked`), không dùng `httpx` riêng.
- `api_state` lưu DB để process restart, script backfill/ad-hoc đều thấy và dừng theo. Nếu vì lý do nào đó worker không đọc được DB → **không gửi** request (fail-closed).
- Trong thời gian ban: WS (nếu còn kết nối) chỉ dùng hiển thị; không lấy lịch sử thay thế; không lách ban bằng đổi proxy/endpoint.

**Quy tắc dữ liệu trễ / restart (chống look-ahead và alert rác):**
- **Signal mới:** chỉ phát khi nến vừa đóng được xử lý trong vòng `SIG_MAX_LATENCY_SEC` (mặc định 120 giây) kể từ `trigger_time`. Các nến thiếu đã đóng quá lâu (backfill sau downtime, coin mới vào universe, hoặc mất nến vì ban 429/418) **không bao giờ** tạo signal/alert/paper trade; được ghi log `missed_bars` kèm lý do (`DOWNTIME`/`RATE_LIMIT_BAN`/`BACKFILL`).
- **Trade OPEN:** được phép replay theo thứ tự các nến đã lỡ trong khoảng `(last_processed_bar, now]` để xác định stop/TP/timeout đúng như lúc chạy; nến nào cũng xử lý lần lượt, cùng quy tắc gap/SL-first như 7.2.
- **B đang ARMED:** chỉ xác nhận trên nến đóng vừa xảy ra trong vòng `B_CONFIRM_MAX_LAG_SEC` (mặc định 30 giây; ARMED luôn được poll HOT 5s nên bình thường không quá 5–10s); nếu nến xác nhận đã bị lỡ quá ngưỡng này (hoặc quá `B_ARM_MIN`), trade chuyển `EXPIRED` lý do `MISSED_DATA` — **không** vào lệnh hồi tố ở giá close cũ.
- **Coin bị delist/ngừng giao dịch:** trade OPEN → đóng khẩn cấp tại giá cuối cùng có được, `status=CANCELLED`, `meta.reason=DELIST` (không tính vào win rate/PnL chuẩn, hiển thị riêng); trade ARMED → `CANCELLED`; không chờ tín hiệu mới.

### 4.6 Web realtime tới browser
- Browser **không bao giờ gọi Binance trực tiếp** (tránh CORS, tránh IP người dùng bị giới hạn, che token).
- Backend đẩy dữ liệu realtime qua **WebSocket nội bộ `/ws/live`** (hoặc SSE `/api/stream`):
  - Gộp dữ liệu mỗi 1 giây: `{symbol, price(mark or close), chg1m, chg5m, chg15m, chg1h, qv5m, volRatio5m, takerBuy5m, score, state, mcap, funding, basis, legDurationMin, legGainPct}` cho các symbol universe. `state` gồm cả `DÀI (>120')` để bạn thấy coin đang bơm nhưng đã quá 2h (hệ thống không alert).
  - Khi có signal mới: đẩy ngay event `signal` (không chờ nhịp 1s) để web nháy dòng và hiện toast.
  - Nếu client chậm/rớt: server chỉ gửi snapshot mới nhất (drop frame cũ), giới hạn 1 connection/user (basic auth).
- REST `/api/live` trả snapshot hiện tại (dùng khi mở trang/fallback).

### 4.7 API key Binance riêng tư (read-only) — có cần không?

**Không cần cho radar.** Toàn bộ dữ liệu thị trường (nến, giá, KL, taker-buy, funding, basis, OI) và market cap (Alpha list + spot supply) đều lấy từ endpoint **công khai**, không cần API key. API key riêng tư **không** cho thêm market cap, **không** tăng hạn mức rate limit công khai (limit tính theo IP), và không giúp phát hiện pump tốt hơn.

**Nếu bạn vẫn muốn cấp key read-only** → dùng cho module tùy chọn **My Account** (tắt mặc định `ENABLE_PRIVATE_ACCOUNT=false`):
- **Quyền key:** chỉ đọc (read-only), đã tắt giao dịch spot/futures, tắt rút tiền/chuyển nội bộ/chuyển phổ thông/margin; **IP whitelist đúng IP VPS**; không dùng key cho việc khác; có thể xoá/rotate bất cứ lúc nào.
- **Chỉ gọi endpoint GET tài khoản:** số dư, vị thế (`positionRisk`), lệnh mở (`openOrders`), lịch sử khớp lệnh (`userTrades`) — dùng phiên bản endpoint hiện hành trong docs Binance tại thời điểm code. **Tuyệt đối không** có code gọi endpoint đặt/hủy/sửa lệnh, đòn bẩy, chuyển tiền; thêm allowlist đường dẫn GET tài khoản trong HTTP client để chặn nhầm.
- **Dùng để làm gì:** hiển thị vị thế thật/số dư/uPnL trên web; đồng bộ fill thật vào `my_trades` để đối chiếu với tín hiệu/paper (xem bạn tự vào lệnh có tốt hơn rule không). Không dùng key này cho tín hiệu hay paper.
- **Tần suất:** 15–30 giây/lần (hoặc chỉ khi mở trang), cache RAM, không ghi log key/signature.
- **Lưu trữ:** `BINANCE_API_KEY`, `BINANCE_API_SECRET` trong `.env` (file quyền 600) hoặc secret file; không lưu DB, không gửi về browser, không commit git.
- **Rủi ro còn lại:** nếu VPS bị chiếm, kẻ xấu chỉ xem được tài khoản/vị thế (không mua bán, không rút/chuyển được), nhưng vẫn lộ thông tin vị thế. Vì vậy key là tùy chọn — khuyến nghị v1 chạy không key, bật module khi thật sự cần theo dõi vị thế thật.

### 4.8 Quy tắc bắt buộc cho script ad-hoc / backfill / nghiên cứu & sự cố 30/12/2026

**Sự cố 30/12/2026 (ghi nhớ):**
- Để kiểm tra nhanh "48h qua có coin nào pump-xả", một script tay gọi trực tiếp `fapi` **không qua RateLimiter**:
  - 2 lần quét 5m 48h cho 313–405 mã, `limit=650` (weight 5/request) → **~1.570–2.025 weight mỗi lần**, cách nhau vài phút.
  - Rồi quét 1m `limit=1500` (weight 10) × 2–3 request cho 60–117 mã → thêm **~1.300–2.500+ weight**.
  - Retry ngay khi gặp 429 (không chờ `Retry-After`) làm nặng thêm.
- Tổng **> 5.000–7.000 weight trong vài phút** so với 2.400 weight/phút → lúc **11:45 VN 30/12** Binance trả **HTTP 418**, header `retry-after: 1182` giây (~19,7 phút), IP bị ban REST tới **~12:05 VN**.
- Kết luận: limiter production là chưa đủ nếu script ngoài vẫn gọi trực tiếp; đồng thời P0 connectivity cũng gọi `/fapi/v1/time` bằng client riêng nên phải đưa vào Gateway.

**Quy tắc mới (bắt buộc, v1.2):**
1. **Một cửa duy nhất:** mọi request REST Binance (app, backfill, test, script phân tích, notebook) đều phải gọi qua `app/binance/rest.py` + RateLimiter/Gateway. Cấm `curl`/`requests`/`httpx`/`fetch` trực tiếp tới `fapi.binance.com` từ bất kỳ script nào. Script ad-hoc chỉ qua `python -m app.tools.scan ...` (dùng chung Gateway, tự check `api_state`, tự tính weight/ETA, in nhật ký).
2. **Ngân sách chia phần (§4.2):** tổng ≤ **1.100 weight/phút** = production scheduled ≤ **700** + reserve **100** + ad-hoc/backfill ≤ **300**. Ad-hoc chỉ dùng phần còn trống sau production + reserve; bị dừng nhận job mới khi production + reserve > 70% tổng (770/phút). Ưu tiên: ARMED/OPEN > HOT > WARM > COLD > backfill > ad-hoc.
3. **Kiểm tra `api_state.blocked_until` trước mỗi request** (kể cả retry); nếu đang bị ban → không gửi gì (kể cả `/time`), in thời gian còn lại và dừng script; nếu không đọc được DB → fail-closed.
4. **Không retry 429/418 ngay:** 429 chờ `Retry-After` (fallback 60s) + jitter; 418 ghi `blocked_until` (retry-after hoặc fallback 2→5→15→30 phút; tái phạm trong 24h nhân đôi, tối đa `BAN_MAX_WAIT_MIN=60`) + `BAN_COOLDOWN_EXTRA_SEC=60`, dừng tới hết hạn; sau ban chạy 50% (`RESUME_AFTER_BAN_FACTOR=0.5`) trong 10 phút (`RESUME_RAMP_MIN=10`) — trạng thái `ramp_until` lưu DB.
5. **Ước lượng weight trước khi quét:** bảng weight klines: limit `[1,100)=1`, `[100,500)=2`, `[500,1000)=5`, `[1000,1500]=10`; `ticker/24hr` all ≈ 40; `exchangeInfo` = 1. Trước khi chạy, tính `tổng_weight`, số batch và ETA sao cho `weight/phút ≤ 300`; ví dụ 314 mã × 5m/48h `limit=650` = 1.570 weight → phải chia **≥6 phút**, ≤260 weight/phút. `ADHOC_MAX_WEIGHT_PER_RUN=600` → một run tối thiểu ~2 phút; không chạy 2 scan ad-hoc song song (khóa DB/advisory lock để đảm bảo).
6. **Tiết kiệm dữ liệu:** pre-screen bằng khung 5m hoặc 15m; chỉ lấy 1m cho **danh sách ngắn** (≤ 10–20 mã) và chỉ lấy **cửa sổ quanh sự kiện ±3h** (limit ~360 → weight 2) thay vì tải 54h × 3 request (weight 22–30/mã). Cache klines vào DB/Parquet, không refetch cùng cửa sổ trong cùng phiên.
7. **Không lạm dụng `/time` hay endpoint rẻ** để thử xem IP còn bị ban hay không — chính lệnh đó cũng có thể gia hạn ban.
8. **Ghi log:** mỗi lần 429/418 ghi `job_runs`/`api_state` (thời điểm, endpoint, `retry_after`, `blocked_until`, `ban_count`); `/healthz` hiển thị `blocked_until` + thời gian còn lại; Telegram cảnh báo hệ thống (`TG_NOTIFY_SYSTEM`).
9. **Không lách ban** bằng đổi endpoint/proxy/IP; chờ đúng hạn; khi cần quét thử nhanh chấp nhận dữ liệu trễ hoặc chờ hết ban.

---

## 5. TÍN HIỆU BƠM GIÁ & TELEGRAM

### 5.1 Định nghĩa chỉ số (tính trên nến 1m đã đóng, tại nến t)

Với `close[i]`, `high[i]`, `low[i]`, `qv[i]` (quote volume), `tb[i]` (taker buy quote), `n[i]` (trades):

- `chg_1m = close[t]/close[t-1] − 1`
- `chg_5m = close[t]/close[t-5] − 1`
- `chg_15m = close[t]/close[t-15] − 1`
- `chg_1h = close[t]/close[t-60] − 1`
- `qv_5m = Σ_{i=t-4..t} qv[i]`; `qv_5m` phải > 0.
- `base_qv_1m = median(qv[i] cho i = t-64..t-5)` — 60 nến, **loại 5 nến gần nhất** để nền không bị nhiễm cú pump. Cần ≥ 30 nến hợp lệ; chưa đủ thì chưa xét tín hiệu (đang warmup). Nến có `qv=0` vẫn là nến hợp lệ (tính là 0). **Nếu `base_qv_1m = 0` → không xét tín hiệu** (tránh chia cho 0 / vol_ratio = ∞).
- `vol_ratio_5m = qv_5m / (5 × base_qv_1m)`
- `taker_buy_5m = Σ_{i=t-4..t} tb[i] / qv_5m` (nếu `qv_5m=0` → không đạt)
- `taker_buy_1m = tb[t]/qv[t]`, `taker_buy_3m = Σ_{t-2..t} tb / Σ_{t-2..t} qv` (bỏ qua nếu mẫu số 0)
- `high_5m = max(high[t-4..t])` (dùng cho stop A)
- `funding_rate` (từ WS mark price, **tỷ lệ thập phân**: 0.0001 = +0.01%, −0.002 = −0.2%), `basis_pct = (mark/index − 1)×100` (điểm phần trăm)
- **Chân bơm / tuổi leg (bộ lọc "chỉ bơm ngắn ≤ 120'")** — mọi mốc là thời gian **đóng nến** trừ `leg_start_at`:
  - Cửa sổ lookback = **240 nến đã đóng gần nhất, kể cả nến tín hiệu**: `i = t−239..t` (tương đương 240 phút tính từ open của nến đầu tới close của nến t). Backfill 240 nến đủ cho cửa sổ này.
  - `base_low = min(low[i] với i = t−239..t)`.
  - `leg_start_at` = **open_time** của nến **muộn nhất** trong cửa sổ có `low[i] ≤ base_low × (1 + 2%)`. Nhánh "không tìm thấy" là **không thể xảy ra** vì chính nến tạo `base_low` luôn thỏa; chỉ cần xử lý trường hợp thiếu lịch sử: nếu chưa đủ 240 nến thì dùng số nến hiện có (vẫn phải đủ ≥65 nến cho baseline), không bịa mốc `t−240m`.
  - `leg_duration_min = (trigger_time − leg_start_at) / 60.000` với `trigger_time = open_time[t] + 60.000` — tuổi chân bơm tại lúc đóng nến tín hiệu (nến đầu tiên của leg, nếu là chính nến t, cho 1 phút). Coin nằm ngang lâu rồi bật → leg ngắn; coin grind tăng đều nhiều giờ → mốc gần nền nhất đã cũ → `leg_duration_min > 120` (bị loại).
  - `leg_gain_pct = close[t] / base_low − 1` — tổng mức tăng từ nền 4h.
  - `chg_24h_pct` (từ ticker24h, tỷ lệ thập phân) — chỉ dùng cho cờ cảnh báo `extended`.

### 5.2 Luật PUMP v1 — chỉ bắt cú bơm/xả mạnh, leg ≤ 120 phút

```
--- ĐIỀU KIỆN SỨC MUA + BIẾN ĐỘNG GIÁ (trên cùng nến đóng t) ---
chg_5m        >= 0.04             (4.0%)
vol_ratio_5m  >= 10.0×            (base_qv_1m phải > 0)
taker_buy_5m  >= 0.65
qv_5m         >= 30,000 USD       (sàn tuyệt đối tránh coin chết)
base_qv_1m    > 0                 (đủ ≥30 nến hợp lệ trong 60 nến nền)
symbol ∈ CORE (mcap 1–500M), hoặc UNKNOWN_WATCH nếu bật proxy + ALERT_UNKNOWN_MCAP

--- BỘ LỌC THỜI GIAN NGẮN: CHỈ BƠM ≤ 120 PHÚT, KHÔNG BẮT GRIND KÉO DÀI ---
leg_duration_min <= 120           (leg_start_at tính tới trigger_time, đơn vị phút)
leg_gain_pct     >= 0.05          (5.0% từ base_low; 0 = tắt)
leg_start_at     >= last_signal_time   (nền/leg phải mở SAU hoặc ĐÚNG lúc đóng nến signal trước)
trigger_time - last_signal_time >= 120 phút   (cooldown cứng; dùng trigger_time, không dùng now)
(symbol, trigger_time) chưa tồn tại
```

- Nếu tất cả điều kiện đúng → tạo **signal PUMP** (mỗi episode/chân bơm chỉ 1 alert).
- **"30'–2h" là khung diễn ra pha bơm→xả cần quan sát, không phải cận dưới của leg.** Luật không đặt leg tối thiểu: leg 5–20 phút vẫn được bắt nếu đủ điều kiện (ví dụ RECALL 23'); chỉ chặn leg > 120 phút.
- **Loại bơm kéo dài nhiều giờ/nhiều ngày:** nếu 5m có nhảy +4% nhưng chân bơm đã chạy >120 phút (giá đã grind tăng từ lâu, không còn nến nào gần nền 2% trong 240 nến) → **không alert**, web chỉ hiện trạng thái `DÀI (>120')`. Ví dụ HANA 19/12 bơm từ 15:00 kéo dài tới 19:30: hệ thống không gửi alert cho các nhịp giữa/sau 2h; nếu có alert ở nhịp đầu thì outcome 120 phút sau đó cũng không tính cú xả tận 20:30 là `XA` (xem mục 6).
- **Không báo lặp trong cùng đợt bơm:** phải hội đủ cả `cooldown 120'` (tính giữa hai `trigger_time`) và `leg_start_at >= last_signal_time` (nền/leg mở sau thời điểm đóng nến signal trước); một cú bơm kéo dài 3–4 tiếng sẽ không bắn nhiều tin. Nếu base mới mở đúng vào phút kế tiếp sau signal trước (`leg_start_at == last_signal_time`), đó là nến mới hoàn toàn sau signal nên hợp lệ sau khi hết cooldown.
- **Hệ quả bảo thủ cần biết:** vì `base_low` neo vào đáy thấp nhất trong 240 nến, một nền mới hình thành ở mức giá **cao hơn** sau signal sẽ chưa được tính là leg mới cho tới khi đáy cũ trượt khỏi cửa sổ 240 nến (hoặc giá quay lại gần đáy cũ). Điều này có thể bỏ lỡ cú bơm thứ hai trong cùng ~4 giờ, nhưng là đánh đổi có chủ ý để không báo lặp cùng một chân bơm; ghi nhận trong phần giới hạn (14.2), không "sửa" bằng cách hạ cooldown.
- **Không nới ngưỡng vì một ca đơn lẻ (quyết định 30/12/2026 — PRLUSDT):** PRLUSDT có cú bơm/xả đẹp nhưng `taker_buy_5m = 0.64 < 0.65` nên **không alert** theo đúng luật hiện tại. Quyết định: **giữ nguyên ngưỡng 0.65**, không mở luồng cảnh báo riêng cho coin mới/unknown, không hạ chuẩn; chạy đủ mẫu rồi mới xem xét nới dần nếu dữ liệu chứng minh cần. Để có căn cứ sau này, ghi **near-miss** (nến suýt đạt, ví dụ thiếu đúng 1 điều kiện) vào bảng/log riêng — **không tạo signal, không alert, không paper/outcome** — và đánh giá lại sau 3–4 tuần (xem §9.2, §13.1).
- **Không** dùng hình nến/depth/OI/RSI… ở v1 (giữ đúng "sức mua + biến động giá").
- Đánh giá ở mỗi nến mới đóng cho symbol, kể cả khi poll thấy nến đó trễ vài giây (trong ngưỡng `SIG_MAX_LATENCY_SEC`). Nến đang chạy dở không dùng để phát tín hiệu (chỉ dùng hiển thị). Nến backfill lịch sử và nến lỡ quá ngưỡng không tạo signal (4.5).
- Ghi kèm **cờ cảnh báo** (không chặn alert, chỉ thêm dòng cảnh báo trong Telegram):
  - `canh_bao_funding_am`: funding ≤ −0.2% (decimal −0.002) hoặc basis ≤ −3% (short đang đông, dễ squeeze — như ID/RECALL).
  - `extended`: chg_15m ≥ +15% hoặc chg_24h ≥ +40% (đã bay xa, rủi ro cao).
  - `mcap_unknown`: nếu coin không có market cap (chỉ có thể alert khi ở UNKNOWN_WATCH và bật cờ tương ứng).

### 5.3 Score 0–100, cooldown, chống spam

**Score** (dùng để sắp xếp web, ưu tiên Telegram khi quá tải, lọc theo ngưỡng nếu muốn):

```
chg_part  = 40 × clamp(chg_5m / 0.10, 0, 1)             # +4% → 16đ, +10% → 40đ
vol_part  = 30 × clamp(log10(max(1, vol_ratio_5m)) / 2, 0, 1)  # 10× → 15đ, 100× → 30đ, <1× → 0đ
taker_part= 30 × clamp((taker_buy_5m − 0.50) / 0.30, 0, 1)     # 65% → 15đ, 80% → 30đ
score = chg_part + vol_part + taker_part                # 0..100
```

- `score` là thông tin xếp hạng (và có thể dùng cho backlog Telegram đang chờ); **điều kiện phát alert vẫn là các điều kiện luật PUMP**, trừ khi cấu hình thêm `SIG_MIN_SCORE_TO_ALERT` (mặc định 0). Với coin không phải candidate, web vẫn có thể hiển thị score ước tính nhưng luôn clamp 0..100.
- **Cooldown/symbol & khóa episode:** **120 phút** giữa hai `trigger_time` (cooldown cứng) **và** `leg_start_at` của cú mới phải `>= last_signal_time` (nền/leg mở sau thời điểm đóng signal trước). `last_signal_time` = `trigger_time` của signal gần nhất **đã lưu** cho symbol (bất kể `alert_status` — kể cả bị cap/TTL), để một episode bị suppress không mở khóa alert sớm. Trong cùng một chân bơm kéo dài nhiều giờ → **chỉ 1 alert duy nhất**; mọi nến thỏa điều kiện trong cooldown/cùng leg đều bị bỏ qua.
- **Chỉ đánh giá trong khung ngắn:** không có module nào theo dõi coin sau 120 phút kể từ signal; không có cảnh báo cho xu hướng tăng/giảm nhiều ngày.
- **Chống trùng:** unique `(symbol, trigger_time)` trên `signals`; `notifications` có **unique `dedupe_key`** (ví dụ `PUMP:{signal_id}`, `DUMP_CONFIRM:{signal_id}`, `DAILY:{YYYY-MM-DD}`) và được enqueue **cùng transaction** với signal/trade tương ứng. Không dựa vào "kiểm tra rồi mới gửi" (có race khi restart).
- **Giới hạn toàn cục:** tối đa **20 alert/giờ** (`SIG_MAX_ALERTS_PER_HOUR`, đếm signal có `alert_status` ∈ {`QUEUED`,`SENT`} trong 60 phút gần nhất theo `trigger_time`). Alert PUMP gửi ngay khi phát hiện (không thể biết trước score của signal tương lai), vì vậy cap áp dụng theo thứ tự thời gian: signal đầu tiên trong giờ chiếm slot; khi đã đủ 20, các signal sau vẫn được lưu + chạy paper/outcome nhưng `alert_status=SUPPRESSED_CAP` (có thể gom đếm vào digest). "Ưu tiên score cao" chỉ áp dụng cho các message **đang chờ** trong outbox khi Telegram chậm/quá tải, không áp dụng để hồi tố signal tương lai. Tránh spam Telegram giờ cao điểm.
- **Tin quá hạn không gửi:** mỗi notification có `expires_at`; PUMP/DUMP_CONFIRM mặc định hết hạn sau `TG_ALERT_TTL_SEC=600` giây. Outbox gặp tin quá hạn thì đánh dấu `EXPIRED` (không gửi một cú pump đã qua điều kiện từ lâu).
- Rate Telegram: worker gửi tuần tự ≤ 1 msg/giây/chat; lỗi 429 đọc `retry_after`; retry tối đa 3 lần; lưu lỗi vào DB. Trong lúc chờ retry, message chưa hết hạn có thể được chọn theo score giảm dần.
- Có thể thêm bộ lọc "khung giờ im lặng" (tùy chọn, mặc định tắt — vì bạn muốn bắt cả phiên Mỹ/Âu).

### 5.4 Telegram — nội dung & loại thông báo

**Tạo bot:** chat `@BotFather` → `/newbot` → lấy token; lấy `chat_id` (nhắn bot rồi gọi `getUpdates` hoặc dùng bot lấy id). Điền `.env`: `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`.

**Mẫu tin PUMP (mặc định BẬT):**

```
🚨 PUMP SIGNAL #1042 — COLLECTUSDT
Giá: 0.03612 | 5m +5.2% | 15m +11.4% | 1h +18.9%
KL 5m: $412.3k (18.3× nền 60') | Taker-buy 5m: 72%
Score 71/100 | MCap $45.2M | QV24 $17.7M
Funding +0.011% | Basis +0.32%
⚠️ Chưa thấy dấu hiệu xả; tự canh đỉnh/phân phối.
Web: http://<host>:8080/?symbol=COLLECTUSDT
Binance: https://www.binance.com/vi/futures/COLLECTUSDT
```
*(Có thể thêm 1 dòng `Leg: 34'/120' | từ nền +9.7%` để bạn biết cú bơm còn mới hay đã chạy lâu.)*

**Các loại thông báo khác (toggles):**
| Loại | Khi nào | Mặc định |
|---|---|---|
| `PUMP` | Ngay khi có signal | **BẬT** |
| `DUMP_CONFIRM` | Khi tín hiệu xả xác nhận của chiến lược B xuất hiện trên một signal đã báo (giá giảm ≥2% từ đỉnh sau signal + taker-buy 3m ≤45%) | **BẬT** (có thể tắt) |
| `PAPER` | Khi paper vào/thoát lệnh (không cần thiết nếu đã xem web) | TẮT |
| `OUTCOME` | Khi đủ 120 phút chấm nhãn cho signal (XA / BAY_TIEP / …) | TẮT |
| `DAILY` | 07:05 giờ VN mỗi ngày: tổng số tín hiệu, tỷ lệ nhãn, PnL paper A/B, top 3 coin | **BẬT** (tùy chọn) |

- Dùng HTML parse mode; escape tên symbol (an toàn); không gửi tin rỗng.
- `notifications` lưu toàn bộ tin chờ gửi → restart không mất tin, không gửi trùng (status SENT kiểm tra trước khi gửi; nếu gửi xong crash trước khi update có thể trùng 1 tin — chấp nhận được, hoặc dùng message_id lưu ngay).
- Lệnh bot tùy chọn (phase cuối): `/status` (số signal hôm nay, số alert, lỗi), `/pause` (tạm dừng alert), `/resume`. Không cần ở v1.

---

## 6. THEO DÕI KẾT QUẢ SAU TÍN HIỆU (XẢ HAY BAY TIẾP)

Mục tiêu chính: trả lời câu hỏi **"coin bắt được tín hiệu bơm thì sau đó xả không hay bay tiếp?"** với dữ liệu thực, để tối ưu bộ lọc/ngưỡng dần.

**Khung đo cứng: 120 phút kể từ tín hiệu.** Không theo dõi, không tính các cú xả xảy ra sau 2 giờ hay các đợt bơm kéo dài nhiều giờ–1 ngày. Nếu sau 2h giá mới xả (hoặc bơm 4 tiếng rồi xả tối) → **không tính là `XA`**; trong khung short-term này nó là "chưa xả trong 2h" (`BAY_TIEP`/`DI_NGANG` tùy mức tăng).

### 6.1 Các chỉ số lưu cho mỗi signal
Horizon **cứng H = 120 phút** kể từ `trigger_time` = close time của nến kích hoạt. `trigger_price = close[t]`. **Chỉ dùng các nến SAU nến kích hoạt** — các nến `k = t+1 … t+120` (close time trong `(trigger_time, trigger_time + 120 phút]`). Không dùng high/low của chính nến kích hoạt vì chúng xảy ra trước thời điểm tín hiệu (tránh đo "bay tiếp" từ cây wick đã có trước đó). Hết 120 phút là chốt, không gia hạn. Mọi cột `_pct` dưới đây là **điểm phần trăm** (5.2 = +5.2%).

- Snapshot lúc tín hiệu: `leg_start_at`, `leg_duration_min`, `base_low`, `leg_gain_pct` (chứng minh cú bơm là ngắn ≤120').
- `peak_price` = max(high[t+1 … t+120]); `max_up_pct = (peak_price / trigger_price − 1) × 100`.
- `peak_at` = **close_time** của nến đạt `peak_price` sớm nhất (nếu nhiều nến cùng high lớn nhất, chọn nến đầu tiên).
- `trough_price` = min(low của các nến **sau nến đỉnh** `peak_bar+1 … t+120`); `trough_at` = close_time của nến đạt min đó sớm nhất. Không lấy low cùng nến với đỉnh vì thứ tự high/low trong 1 nến 1m là không xác định. Nếu đỉnh nằm ở nến cuối `t+120` (không có nến sau) → `trough_price=NULL`, `max_dd_from_peak_pct=0`, `dump_duration_min=NULL` (không suy ra cú xả sau đỉnh).
- `max_dd_from_peak_pct = (trough_price / peak_price − 1) × 100`; `trough_vs_trigger_pct = (trough_price / trigger_price − 1) × 100`.
- `time_to_peak_min = (peak_at − trigger_time)/60.000`; `time_to_trough_min = (trough_at − trigger_time)/60.000`.
- `pump_duration_min = (peak_at − leg_start_at)/60.000`; `dump_duration_min = (trough_at − peak_at)/60.000` (trough nằm sau peak nên luôn ≥ 1 nến).
- Returns theo giá close tại đúng mốc sau tín hiệu: `ret_5m_pct` = `(close[t+5]/trigger_price − 1) × 100`, tương tự `+15m, +30m, +60m, +120m` (điểm phần trăm; nếu thiếu nến → NULL).
- `funding_at_peak`, `basis_at_peak` (tùy chọn, lấy từ snapshot gần nhất trong RAM/DB nếu có).
- Cập nhật bởi `outcome_evaluator` mỗi khi có nến mới của symbol; khi hết H + buffer 2 phút và đủ 120 nến sau tín hiệu → chốt `outcome_status=DONE`, gắn `label`. Nếu sau **240 phút kể từ `trigger_time`** vẫn thiếu nến (mất dữ liệu kéo dài) → chốt `INCOMPLETE`, không gắn nhãn, loại khỏi thống kê nhãn. **Không mở rộng horizon.**

### 6.2 Luật gắn nhãn (có thể đổi ngưỡng & tính lại bằng SQL)

Các ngưỡng mặc định (điểm phần trăm): `OUTCOME_UP_PCT=5`, `OUTCOME_DUMP_PCT=5`, `OUTCOME_DUMP_BELOW_ENTRY_PCT=2` (tức 5%, 5%, 2%).

```
did_dump = (max_dd_from_peak_pct <= -5) AND (trough_vs_trigger_pct <= -2)   # các nến sau signal tới +120'
did_up   = (max_up_pct >= +5)                                                # các nến sau signal tới +120'

label (chỉ gắn khi outcome_status=DONE):
  did_dump && !did_up  -> XA               (xả trong 2h, không bay tiếp đáng kể)
  did_up   && !did_dump-> BAY_TIEP         (bay tiếp; không có cú xả đủ mạnh trong 2h)
  did_dump && did_up   -> VUA_LEN_VUA_XA   (vừa lên rồi xả, tất cả trong 2h)
  còn lại              -> DI_NGANG         (đi ngang/không đủ biên trong 2h)
```

- **Ý nghĩa short-term:** `XA` = có thể short thắng trong khung ≤2h (về lý thuyết; phí/slippage xem paper). Cú nào bơm 3–5 tiếng mới xả, hoặc xả sau 120' kể từ `trigger_time` → không bao giờ thành `XA` trong bảng này. Các cú `INCOMPLETE` bị loại khỏi tỷ lệ nhãn (có cột đếm riêng).
- Lý do tách "DUMP_BELOW_ENTRY ≥2%": nếu giá chỉ giảm từ đỉnh nhưng vẫn trên giá tín hiệu → short kiểu vào ngay không có lãi (thậm chí lỗ phí). Chỉ số thô vẫn lưu đủ để bạn đổi định nghĩa (ví dụ xét "xả ≥5% từ đỉnh" bất kể dưới entry hay không).
- Giới hạn dữ liệu: với nến 1m, `max_dd` chỉ xét low của các nến **sau** nến đỉnh; nếu high và low cùng nằm trong một nến thì không giả định low xảy ra sau high. Đây là quy ước thận trọng, tất định, tránh thổi phồng tỷ lệ `XA`.
- Thống kê trên web sẽ hiển thị cả: tỉ lệ nhãn, median max_up, median max_dd_from_peak, median `dump_duration_min`, phân bố theo score/khung giờ/mcap/vol/taker-buy.

---

## 7. PAPER TRADING SHORT

**Nguyên tắc:** paper chỉ mô phỏng trên dữ liệu nến 1m thực; **không đặt lệnh thật**; **không DCA, không nhồi thêm lệnh**; mỗi chiến lược tối đa 1 vị thế/symbol; mỗi tín hiệu chạy song song 2 chiến lược độc lập A và B (2 lệnh riêng, ghi riêng, không phải DCA).

### 7.1 Hai chiến lược

**A — VÀO NGAY (`A_IMMEDIATE`)** — kiểm định cách "vào ngay khi thấy tín hiệu bơm":
- Entry: short tại **close nến tín hiệu** (`trigger_time`, giá tham chiếu `close[t]`) với adverse slippage (thực tế bạn thấy alert trễ vài giây, nên coi đây là kịch bản lạc quan về giá; slippage bù một phần). Giá khớp hiệu dụng `entry_price = trigger_price × (1 − slippage_rate)`.
- Stop: `high_5m × 1.01` (đỉnh 5 nến +1%, dùng giá thị trường chưa slippage), TP: `entry_price × 0.95` (−5% từ giá khớp hiệu dụng).
- Timeout: **60 phút** kể từ `trigger_time` → thoát tại close nến `t+60` (= `trigger_time + 60'`) + slippage. Không bao giờ quá `trigger_time + 120'`.
- Không kéo TP/trailing ở v1. Chỉ xét các nến **sau nến tín hiệu** `t+1 … t+60`.

**B — CHỜ XẢ XÁC NHẬN (`B_CONFIRM`)** — mô phỏng cách bạn canh xả:
- "Arm" trong **90 phút** sau signal: từ `trigger_time` tới `trigger_time + 90'` (nến xác nhận phải đóng trong khoảng này). Trong lúc arm, theo dõi `peak_ref = max(high)` quan sát được từ **nến tín hiệu trở đi**; khởi tạo `peak_ref = high[t]` (đã biết tại `trigger_time`, không phải look-ahead), mỗi nến đóng mới cập nhật `peak_ref = max(peak_ref, high[k])`.
- Xác nhận (trên nến 1m đã đóng `k ≥ t+1`): `close[k] / peak_ref − 1 ≤ −0.02` **VÀ** `taker_buy_3m[k] ≤ 0.45` (taker-buy 3 nến kết thúc tại k).
- Nếu tín hiệu xả xác nhận xuất hiện → entry short tại **close nến xác nhận** + slippage (`entry_ref_price = close[k]`, `opened_at = close_time[k]`); gửi Telegram `DUMP_CONFIRM` (nếu bật).
  - Stop: `peak_ref × 1.005` (đỉnh pump chưa bị vượt + 0.5%; chốt `peak_ref` tại lúc entry), TP: `entry_price × 0.95` (−5% từ giá khớp hiệu dụng).
  - Timeout: **60 phút kể từ entry NHƯNG không quá 120 phút kể từ `trigger_time`** (`expires_at = min(opened_at + 60', trigger_time + 120')`). Ví dụ xác nhận ở phút thứ 80 sau tín hiệu → chỉ còn tối đa 40 phút để chạy. Chỉ xét các nến sau nến xác nhận.
- Nếu hết **90 phút** (`trigger_time + 90'`) không xác nhận → trade `EXPIRED` (không vào lệnh, không tính PnL). Nến xác nhận bị lỡ quá `B_CONFIRM_MAX_LAG_SEC` (restart/mất mạng) cũng → `EXPIRED` lý do `MISSED_DATA`, **không vào hồi tố** (4.5).
- Toàn bộ vòng đời B ≤ **120 phút kể từ `trigger_time`** — khớp đúng khung "bơm & xả" (leg ≤120').

> Ghi chú: B dùng đúng các dấu hiệu phân phối đã thấy trong 5 cú ngày 25–26/12 (taker-buy tụt, giá gãy khỏi đỉnh). Nếu chạy thực tế bạn cũng có thể tự canh giống B sau khi nhận alert A.

### 7.2 Quy tắc khớp lệnh, phí, slippage, funding (cố định, công khai trong stats)

- **Đơn vị:** notional cố định **$100/lệnh** tại thời điểm khớp entry (`qty = notional / entry_price`); chỉ để tính %/USD nhất quán, không compounding, không đòn bẩy/thanh lý.
- **Phí:** taker `0.05%` mỗi chiều (`PAPER_FEE_RATE=0.0005`), tính trên notional thực của từng chiều:
  `fees_usd = notional × fee_rate × (1 + exit_price / entry_price)` (vào = $100, ra = qty × exit_price).
- **Slippage:** `0.10%` mỗi chiều (mặc định cho coin mỏng; `PAPER_SLIPPAGE_RATE=0.001`), **đưa thẳng vào giá khớp hiệu dụng**:
  - Short vào lệnh: `entry_price = entry_ref_price × (1 − slippage_rate)` (bán được giá thấp hơn — bất lợi).
  - Short thoát lệnh: `exit_price = exit_ref_price × (1 + slippage_rate)` (mua lại giá cao hơn — bất lợi), cho mọi lý do thoát (TP, SL, TIME).
  - `entry_ref_price` / `exit_ref_price` là giá thị trường thô (close tín hiệu/close xác nhận; stop/TP/open gap/close timeout) được **lưu riêng** trong DB.
  - **Không cộng slippage lần thứ hai vào `cost_pct`** — nó đã nằm trong `entry_price`/`exit_price`. Bảng độ nhạy 0.10% / 0.25% / 0.50% mỗi chiều được tính lại **xấp xỉ từ `entry_ref_price`/`exit_ref_price` đã lưu** (giữ nguyên mức TP/SL gốc, không chạy lại state machine; chỉ dùng để ước lượng độ nhạy, không phải kết quả chính).
- **Vào lệnh:** tại close nến kích hoạt (A) hoặc close nến xác nhận (B), dùng giá tham chiếu rồi trừ slippage như trên.
- **Thoát lệnh** — xét tuần tự từng nến 1m **sau nến entry** (`t+1, t+2, …` đến `expires_at = min(opened_at + 60', trigger_time + 120')`; A có `opened_at = trigger_time` nên `expires_at = trigger_time + 60'`):
  1. **Gap ở open** (ưu tiên trước high/low): nếu `open ≥ stop` → `exit_ref = open`, lý do SL; nếu `open ≤ TP` → `exit_ref = open`, lý do TP. (Không thể vừa mở gap trên stop vừa dưới TP.)
  2. Nếu không gap: nếu cả `high ≥ stop` và `low ≤ TP` trong cùng nến → **tính SL trước** (thận trọng); ngược lại nếu `high ≥ stop` → `exit_ref = stop`; nếu `low ≤ TP` → `exit_ref = TP`.
  3. Nếu nến đó là nến cuối cùng có `close_time == expires_at` và chưa chạm SL/TP → `exit_ref = close`, lý do TIME (không giữ quá 120 phút kể từ `trigger_time`).
  4. `exit_price = exit_ref × (1 + slippage_rate)`; dùng taker cho cả hai chiều (không thưởng maker/limit).
  - `MFE% = max(0, (entry_price − min_low)/entry_price × 100)`; `MAE% = max(0, (max_high − entry_price)/entry_price × 100)` — tính từ `entry_price` hiệu dụng trên các nến trong thời gian giữ (tới lúc đóng); clamp ≥ 0 để không bị điểm âm khi giá chưa từng vượt entry.
- **Funding:** dùng lịch thực của từng symbol — `nextFundingTime (T)` từ WS mark price + `fundingIntervalHours` từ `/fapi/v1/fundingInfo` (không hardcode 4h; nếu thiếu thông tin thì mặc định 8h theo chuẩn Binance). Với **mỗi** mốc settlement `t_f` nằm trong `(opened_at, closed_at]`:
  - `funding_usd += qty × mark_price(t_f) × funding_rate(t_f)` — dấu dương = short **nhận**, âm = short **trả**; `mark_price(t_f)` là mark tại settlement, `funding_rate(t_f)` là rate cuối cùng quan sát trước/ngay settlement (lưu `funding_events` JSON để audit). Không dùng `funding_rate × notional_entry` cố định vì notional theo mark thay đổi.
- **Công thức PnL (slippage đã nằm trong giá hiệu dụng, không trừ trùng):**
  - `qty = notional / entry_price`
  - `pnl_pct_gross = (entry_price − exit_price) / entry_price × 100` (short)
  - `fee_pct = fees_usd / notional × 100` (công thức `fees_usd` ở trên)
  - `funding_pct = funding_usd / notional × 100` (có dấu)
  - `pnl_pct_net = pnl_pct_gross − fee_pct + funding_pct`
  - `pnl_usd = notional × pnl_pct_net / 100`
  - `slippage_usd` chỉ lưu để hiển thị/audit (đã phản ánh trong `entry_price`/`exit_price`), **không** đưa vào `cost_pct`.
- **Trạng thái trade:** `ARMED` (chỉ B, chờ xác nhận) → `OPEN` → `CLOSED` (`exit_reason` ∈ `TP/SL/TIME`); hoặc `EXPIRED` (B không xác nhận trong 90'), `CANCELLED` (delist/mất dữ liệu/thủ công). `EXPIRED`/`CANCELLED` không có PnL.
- **Restart an toàn:** trade OPEN lưu `last_processed_bar`; restart → fetch nến thiếu từ Binance cho các symbol OPEN rồi xử lý tiếp đúng thứ tự; không tạo trade trùng nhờ unique `(signal_id, strategy)`. B ARMED không retro-entry (4.5).
- **Tùy chọn (mặc định tắt):** không mở paper B nếu lúc xác nhận funding ≤ −0.2% hoặc basis ≤ −3% (cờ bẫy short đông). Ghi log riêng để so sánh sau này nếu bật.

### 7.3 Những gì sẽ được đo (trang Paper & Stats)
- Tổng số tín hiệu, số paper trade A/B, số lệnh TP/SL/TIME/EXPIRED/CANCELLED, số **B chưa từng vào lệnh**; nếu bật `PAPER_MAX_OPEN_PER_STRATEGY>0` thì báo cáo riêng số signal bị bỏ vì chạm cap (không trộn vào kết quả).
- **Định nghĩa mẫu số:** `win rate`, `avg pnl_pct_net`, `expectancy`, `profit factor`, `drawdown` chỉ tính trên trade **CLOSED** (có PnL) — **không** tính `EXPIRED`/`CANCELLED` vào win rate. Báo cáo thêm **fill rate của B** = số B vào lệnh / tổng signal, và expectancy theo *mỗi signal* (B chưa vào = 0) để đánh giá đúng chiến lược chờ xả.
- Avg/median `pnl_pct_net`, tổng PnL USD (trên $100/lệnh), chuỗi lỗ dài nhất, drawdown đường equity paper (theo thứ tự thời gian).
- MFE/MAE trung bình (để biết TP −5% có quá gần/xa, stop có quá chặt).
- So sánh A vs B; thống kê theo: giờ VN (0–23), bucket market cap (1–10M, 10–50M, 50–200M, 200–500M), bucket `vol_ratio_5m`, bucket `taker_buy_5m`, bucket score, bucket `funding/basis`, độ rộng `chg_5m`, và độ nhạy slippage (recompute từ `entry_ref_price`/`exit_ref_price`).
- Tỉ lệ nhãn outcome: XA / BAY_TIEP / VUA_LEN_VUA_XA / DI_NGANG theo thời gian; hiển thị riêng số `INCOMPLETE` và loại khỏi mẫu số tỷ lệ.

---

## 8. WEB DASHBOARD & API

### 8.1 Các trang (responsive, dùng được trên điện thoại)

1. **Dashboard `/`** — bảng realtime universe (sort/filter):
   - Cột: Symbol | Giá | 1m% | 5m% | 15m% | 1h% | Leg (phút)/120 | Vol 5m / nền (×) | Taker-buy 5m | Score | Trạng thái | MCap | QV24 | Funding | Basis.
   - Trạng thái: `COLD/WARM/HOT`, `PUMP vừa báo` (highlight đỏ/cam), `DÀI (>120') — không alert`, `ARMED`, `OPEN (A/B)`, `Cảnh báo: discount/funding âm`.
   - Filter tab: Tất cả | Tín hiệu hôm nay | Đang pump | Có lệnh paper | Unknown mcap. Sort mặc định theo score giảm dần.
   - Bấm dòng → modal: biểu đồ nến 1m/5m (Lightweight Charts) + marker tín hiệu + thông tin signal gần nhất + các paper trade liên quan + link Binance + tab **“Phân tích đa sàn”** (nếu có snapshot external §16: cơ cấu volume theo sàn, DEX liquidity, risk brief AI nếu bật; ghi rõ nguồn/thời điểm/stale).
   - Thanh trạng thái trên cùng: giờ VN, số coin theo dõi, WS sống/chết, weight REST đã dùng/phút + phần production/reserve/ad-hoc, signal hôm nay, số tin chờ gửi, **`blocked_until` (nếu đang bị ban)**.
2. **Signals `/signals`** — lịch sử tín hiệu: thời gian VN, symbol, giá, chg, vol, taker-buy, score, mcap, trạng thái outcome, nhãn, max up, max DD từ đỉnh, returns, cảnh báo; filter theo ngày/nhãn/symbol; bấm vào xem chi tiết + **tab “Phân tích đa sàn”** (chỉ hiển thị với signal; không làm ảnh hưởng alert Binance).
3. **Paper `/paper`** — 2 tab A/B (hoặc chung với cột strategy): thẻ tổng quan (win rate, avg net, PF, tổng PnL, số lệnh) + bảng trade ARMED/OPEN/CLOSED/EXPIRED, exit reason, PnL gross/net, MFE/MAE; filter.
4. **Stats `/stats`** — bảng tổng hợp (SQL GROUP BY) + biểu đồ cột đơn giản (CSS/SVG): phân bố nhãn, win rate & avg net theo giờ VN/mcap bucket/score bucket/vol bucket/taker bucket; so sánh A vs B; độ nhạy slippage. Nút "Tính lại nhãn" (tùy chọn) chạy lại luật label với ngưỡng hiện tại trên dữ liệu signals (không phải backtest trade, chỉ phân loại lại).
5. **Cài đặt `/settings`** — form sửa ngưỡng signal/paper/telegram (lưu DB, hot-reload), nút gửi Telegram test, hiển thị health & rate-limit, bật/tắt cảnh báo.
6. **My Account `/account`** *(tùy chọn, tắt mặc định — cần read-only key)* — số dư, vị thế thật, lệnh mở, uPnL, lịch sử fill thật (`userTrades`); hiển thị cạnh tín hiệu/paper để đối chiếu. Không có key → trang ẩn.

### 8.2 API chính (JSON)

| Method | Endpoint | Mô tả |
|---|---|---|
| GET | `/api/healthz` | DB, WS age, poller heartbeat, queue Telegram |
| GET | `/api/live` | Snapshot bảng realtime |
| WS/SSE | `/ws/live` (hoặc `/api/stream`) | Đẩy dữ liệu mỗi ~1s + event `signal` |
| GET | `/api/symbols` | Danh sách symbol universe + thống tin mcap/qv24/last |
| GET | `/api/klines?symbol=&interval=1m,5m&limit=&before=` | Nến cho biểu đồ (5m tổng hợp từ 1m) |
| GET | `/api/signals?from=&to=&label=&symbol=&page=` | Danh sách tín hiệu |
| GET | `/api/signals/{id}` | Chi tiết signal + outcome + paper trades + external context summary (nếu có) |
| GET | `/api/signals/{id}/context` | Snapshot đa sàn/DEX + risk score + AI analysis (nếu bật) cho signal; trả `missing/stale` nếu chưa có |
| POST | `/api/signals/{id}/context/refresh` | Yêu cầu làm mới enrichment (giới hạn rate, chỉ với signal) |
| GET | `/api/paper?strategy=&status=&page=` | Bảng paper trades |
| GET | `/api/paper/summary?strategy=&from=&to=` | KPI tổng hợp |
| GET | `/api/stats/breakdown?dim=hour,mcap,score,vol_ratio,taker,funding` | Bảng GROUP BY cho Stats |
| GET/PUT | `/api/settings` | Đọc/ghi tham số (validate khoảng) |
| POST | `/api/telegram/test` | Gửi tin test tới chat cấu hình |
| GET | `/api/account/summary` | *(tùy chọn, read-only key)* Số dư, uPnL, vị thế thật, lệnh mở |
| GET | `/api/account/trades?symbol=&from=&to=` | *(tùy chọn)* Fill thật để đối chiếu signal/paper |
| GET | `/metrics` | Text metrics đơn giản cho debug (ws_age, rest_weight, rest_weight_prod/reserve/adhoc, blocked_remaining_s, signals_today, trades_open, notify_pending, external_context_pending/failed) |

- Auth: HTTP Basic (username/password env) cho toàn bộ UI/API; **miễn `/api/healthz`** (compose healthcheck gọi endpoint này không kèm auth). Không mở MySQL port ra host.
- Phân trang chuẩn `page`, `page_size` ≤ 200; mọi thời gian trả ISO UTC + chuỗi giờ VN hoặc trả epoch ms và JS format.

---

## 9. CƠ SỞ DỮ LIỆU MYSQL

**MySQL 8.4, charset `utf8mb4`, collation `utf8mb4_0900_ai_ci`, timezone UTC, InnoDB.** Tất cả timestamp là `BIGINT` epoch ms (tránh lỗi timezone). Khởi tạo bằng `sql/001_schema.sql` (volume `./sql:/docker-entrypoint-initdb.d:ro`; MySQL chạy mọi file `.sql` theo thứ tự tên).

### 9.1 Bảng & DDL cốt lõi

```sql
-- 1) Danh mục coin & market cap
CREATE TABLE symbols (
  symbol            VARCHAR(24) PRIMARY KEY,
  base_asset        VARCHAR(24) NOT NULL,
  status            VARCHAR(16) NOT NULL DEFAULT 'TRADING',
  price_precision   TINYINT NULL,
  qty_precision     TINYINT NULL,
  onboard_date      BIGINT NULL,               -- epoch ms
  token_source      VARCHAR(16) NULL,           -- alpha|spot|manual|unknown
  token_ref         VARCHAR(80) NULL,           -- alphaId/tokenId hoặc base spot (PEPE...)
  chain_id          VARCHAR(16) NULL,
  contract_address  VARCHAR(255) NULL,  -- nâng 255 ở migration 003 (địa chỉ Alpha có thể >80)
  market_cap_usd    DOUBLE NULL,
  circulating_supply DOUBLE NULL,
  manual_mcap_usd   DOUBLE NULL,
  mcap_source       VARCHAR(24) NULL,           -- binance_alpha|binance_spot|manual|oi_proxy|unknown
  mcap_price_source VARCHAR(24) NULL,           -- spot|alpha|mark_fallback|manual
  mcap_stale        TINYINT(1) NOT NULL DEFAULT 0,
  mcap_updated_at   BIGINT NULL,
  qv24_usd          DOUBLE NULL,
  price_change_24h_pct DOUBLE NULL,
  last_price        DOUBLE NULL,
  in_universe       TINYINT(1) NOT NULL DEFAULT 0, -- 1 nếu thuộc CORE hoặc UNKNOWN_WATCH đang được poll
  universe_reason   VARCHAR(32) NULL,           -- core|unknown_watch|out_of_range|unknown
  hysteresis_count  TINYINT NOT NULL DEFAULT 0, -- số lần liên tiếp rơi ra biên rộng (mcap/qv24) khi đã ở CORE
  updated_at        BIGINT NOT NULL,
  INDEX idx_universe (in_universe),
  INDEX idx_mcap (market_cap_usd)
) ENGINE=InnoDB;

-- 2) Nến 1m (dữ liệu gốc, giữ 30–60 ngày)
CREATE TABLE klines_1m (
  symbol            VARCHAR(24) NOT NULL,
  open_time         BIGINT NOT NULL,            -- ms UTC
  open              DOUBLE NOT NULL,
  high              DOUBLE NOT NULL,
  low               DOUBLE NOT NULL,
  close             DOUBLE NOT NULL,
  volume_base       DOUBLE NOT NULL,
  quote_volume      DOUBLE NOT NULL,
  trades            INT NOT NULL,
  taker_buy_base    DOUBLE NOT NULL,
  taker_buy_quote   DOUBLE NOT NULL,
  PRIMARY KEY (symbol, open_time),
  KEY idx_open_time (open_time)
) ENGINE=InnoDB;

-- 3) Tín hiệu PUMP + kết quả sau tín hiệu
CREATE TABLE signals (
  id                BIGINT AUTO_INCREMENT PRIMARY KEY,
  symbol            VARCHAR(24) NOT NULL,
  trigger_time      BIGINT NOT NULL,            -- CLOSE time nến kích hoạt (ms UTC) = open_time + 60.000
  detected_at       BIGINT NOT NULL,            -- thời điểm hệ thống phát hiện (ms)
  trigger_price     DOUBLE NOT NULL,            -- close nến kích hoạt
  leg_start_at      BIGINT NULL,                -- open_time của nến nền muộn nhất trong 240 nến
  leg_duration_min  INT NULL,                   -- (trigger_time − leg_start_at)/60.000; bắt buộc ≤ 120
  base_low          DOUBLE NULL,                -- đáy thấp nhất trong cửa sổ 240 nến (gồm nến kích hoạt)
  leg_gain_pct      DOUBLE NULL,                -- ĐIỂM PHẦN TRĂM: (close/base_low − 1)*100 (5.0 = +5%)
  chg_1m_pct        DOUBLE NULL,                -- các cột *_pct: ĐIỂM PHẦN TRĂM (4.25 = +4.25%)
  chg_5m_pct        DOUBLE NOT NULL,
  chg_15m_pct       DOUBLE NULL,
  chg_1h_pct        DOUBLE NULL,
  qv_5m             DOUBLE NOT NULL,
  vol_ratio_5m      DOUBLE NOT NULL,
  taker_buy_1m      DOUBLE NULL,                -- tỷ lệ thập phân 0..1
  taker_buy_5m      DOUBLE NOT NULL,
  score             DOUBLE NOT NULL,
  market_cap_usd    DOUBLE NULL,
  qv24_usd          DOUBLE NULL,
  funding_rate      DOUBLE NULL,                -- tỷ lệ thập phân, -0.002 = -0.2%
  basis_pct         DOUBLE NULL,                -- điểm phần trăm
  flags             JSON NULL,                  -- {funding_neg:true, extended:false, mcap_unknown:false}
  alert_status      ENUM('NONE','QUEUED','SENT','SUPPRESSED_CAP','SUPPRESSED_STALE','FAILED') NOT NULL DEFAULT 'NONE',
  -- outcome (horizon 120 phút, chỉ dùng nến SAU nến kích hoạt t+1..t+120)
  outcome_status    ENUM('PENDING','DONE','INCOMPLETE') NOT NULL DEFAULT 'PENDING',
  peak_price        DOUBLE NULL,                -- max high[t+1..t+120]
  peak_at           BIGINT NULL,                -- close_time nến đạt peak đầu tiên
  peak_pct          DOUBLE NULL,                -- max_up_pct, điểm phần trăm
  trough_price      DOUBLE NULL,                -- min low sau nến đỉnh
  trough_at         BIGINT NULL,                -- close_time nến đạt trough đầu tiên
  max_dd_from_peak_pct DOUBLE NULL,             -- (trough/peak − 1)*100
  trough_vs_trigger_pct DOUBLE NULL,            -- (trough/trigger − 1)*100
  time_to_peak_min  INT NULL,                   -- (peak_at − trigger_time)/60.000
  time_to_trough_min INT NULL,
  pump_duration_min INT NULL,                   -- (peak_at − leg_start_at)/60.000
  dump_duration_min INT NULL,                   -- (trough_at − peak_at)/60.000, trough luôn sau peak
  ret_5m_pct        DOUBLE NULL,                -- (close[t+k]/trigger_price − 1)*100, điểm phần trăm
  ret_15m_pct       DOUBLE NULL,
  ret_30m_pct       DOUBLE NULL,
  ret_60m_pct       DOUBLE NULL,
  ret_120m_pct      DOUBLE NULL,
  label             ENUM('XA','BAY_TIEP','VUA_LEN_VUA_XA','DI_NGANG') NULL,
  outcome_evaluated_at BIGINT NULL,
  UNIQUE KEY uq_sym_trigger (symbol, trigger_time),
  KEY idx_detected (detected_at),
  KEY idx_label (label),
  KEY idx_outcome_status (outcome_status)
) ENGINE=InnoDB;

-- 4) Paper trades (A & B)
CREATE TABLE paper_trades (
  id                BIGINT AUTO_INCREMENT PRIMARY KEY,
  signal_id         BIGINT NOT NULL,
  strategy          ENUM('A_IMMEDIATE','B_CONFIRM') NOT NULL,
  symbol            VARCHAR(24) NOT NULL,
  status            ENUM('ARMED','OPEN','CLOSED','EXPIRED','CANCELLED') NOT NULL,
  armed_until       BIGINT NULL,                -- B: trigger_time + 90' (close time)
  confirmed_at      BIGINT NULL,                -- B: close_time nến xác nhận
  opened_at         BIGINT NULL,                -- close_time nến entry (A = trigger_time)
  entry_ref_price   DOUBLE NULL,                -- giá thị trường thô (close tín hiệu / close xác nhận)
  entry_price       DOUBLE NULL,                -- giá khớp hiệu dụng = entry_ref * (1 − slippage)
  stop_price        DOUBLE NULL,
  tp_price          DOUBLE NULL,                -- entry_price * 0.95
  expires_at        BIGINT NULL,                -- min(opened_at + 60', trigger_time + 120') (close time)
  peak_ref_price    DOUBLE NULL,                -- B: đỉnh tham chiếu giữ cố định từ lúc xác nhận
  notional_usd      DOUBLE NOT NULL DEFAULT 100, -- notional tại entry (qty = notional/entry_price)
  fees_usd          DOUBLE NOT NULL DEFAULT 0,  -- chi phí dương: notional*fee*(1+exit_price/entry_price)
  slippage_usd      DOUBLE NOT NULL DEFAULT 0,  -- CHỈ để audit; đã nằm trong entry_price/exit_price, không trừ lại
  funding_usd       DOUBLE NOT NULL DEFAULT 0,  -- dòng tiền CÓ DẤU: dương = short nhận, âm = short trả
  funding_events    JSON NULL,                  -- [{t, mark, rate, usd}, ...] các mốc settlement đi qua
  closed_at         BIGINT NULL,                -- close_time nến thoát
  exit_ref_price    DOUBLE NULL,                -- giá thô: stop/TP/open gap/close timeout
  exit_price        DOUBLE NULL,                -- giá khớp hiệu dụng = exit_ref * (1 + slippage)
  exit_reason       ENUM('TP','SL','TIME') NULL, -- chỉ set khi CLOSED; EXPIRED/CANCELLED để NULL
  pnl_pct_gross     DOUBLE NULL,                -- (entry_price − exit_price)/entry_price*100 (đã gồm slippage)
  pnl_pct_net       DOUBLE NULL,                -- gross − fee_pct + funding_pct
  pnl_usd           DOUBLE NULL,
  mfe_pct           DOUBLE NULL,                -- tính từ entry_price hiệu dụng
  mae_pct           DOUBLE NULL,
  last_processed_bar BIGINT NULL,               -- open_time nến đã xử lý gần nhất (reconcile sau restart)
  meta              JSON NULL,                  -- ví dụ {expired_reason:'MISSED_DATA'|'NO_CONFIRM', skipped:...}
  UNIQUE KEY uq_sig_strategy (signal_id, strategy),
  KEY idx_status (status),
  KEY idx_symbol_status (symbol, status),
  KEY idx_opened (opened_at)
) ENGINE=InnoDB;

-- 5) Outbox thông báo Telegram
CREATE TABLE notifications (
  id                BIGINT AUTO_INCREMENT PRIMARY KEY,
  dedupe_key        VARCHAR(96) NOT NULL,       -- PUMP:{signal_id} | DUMP_CONFIRM:{signal_id} | DAILY:{date} ...
  kind              ENUM('PUMP','DUMP_CONFIRM','PAPER','OUTCOME','DAILY','TEST') NOT NULL,
  signal_id         BIGINT NULL,
  chat_id           VARCHAR(32) NOT NULL,
  text              TEXT NOT NULL,
  status            ENUM('PENDING','SENT','FAILED','EXPIRED') NOT NULL DEFAULT 'PENDING',
  attempts          TINYINT NOT NULL DEFAULT 0,
  next_attempt_at   BIGINT NULL,                -- backoff retry (epoch ms)
  expires_at        BIGINT NULL,                -- tin quá hạn → EXPIRED, không gửi
  created_at        BIGINT NOT NULL,
  sent_at           BIGINT NULL,
  error             TEXT NULL,
  UNIQUE KEY uq_dedupe (dedupe_key),
  KEY idx_status (status, next_attempt_at, created_at),
  KEY idx_signal (signal_id)
) ENGINE=InnoDB;
```

### 9.2 Bảng phụ (nhỏ)
- `app_settings (k VARCHAR(64) PRIMARY KEY, v JSON NOT NULL, updated_at BIGINT)` — lưu tham số UI sửa được (sources: env làm mặc định, DB ghi đè).
- `api_state (k VARCHAR(64) PRIMARY KEY, v JSON NOT NULL, updated_at BIGINT)` — **trạng thái rate limit dùng chung mọi process/script (v1.2):** `blocked_until_ms` (epoch ms; sau 429/418), `blocked_reason` (`429|418`), `last_status_at_ms`, `last_retry_after_s`, `last_418_at_ms`, `ban_count`, `ramp_until_ms`, `last_worker`. Mọi request `fapi` phải đọc bảng này trước khi gửi; ghi atomic `max(existing,new)`; không đọc được DB → fail-closed.
- `collector_state (symbol PK, tier ENUM('COLD','WARM','HOT'), last_closed_open_time BIGINT, last_poll_at BIGINT, backfill_done TINYINT, note)` — `last_closed_open_time` là open_time nến đã đóng cuối cùng đã xử lý; `tier` không được hạ COLD khi còn trade ARMED/OPEN; dùng cho resume/reconcile.
- `signal_near_misses (id BIGINT AUTO_INCREMENT PRIMARY KEY, symbol VARCHAR(24), bar_open_time BIGINT, trigger_time BIGINT, score DOUBLE NULL, failed_conditions JSON, metrics JSON, created_at BIGINT, UNIQUE KEY uq_nm (symbol, bar_open_time), INDEX idx_nm_time (trigger_time))` — *(v1.2, chỉ quan sát)* ghi các nến suýt đạt luật (ví dụ thiếu đúng 1 điều kiện như PRL taker 0.64) để đánh giá ngưỡng sau 3–4 tuần; **không tạo signal, không notification, không paper/outcome**; retention 30 ngày; giới hạn ghi để tránh phình (chỉ khi đạt ≥3/4 điều kiện chính).
- `external_asset_map (base_asset VARCHAR(24), provider VARCHAR(24), external_id VARCHAR(128), provider_symbol VARCHAR(64), chain_id VARCHAR(32), contract_address VARCHAR(128), match_status ENUM('matched','ambiguous','unmatched'), confidence DOUBLE NULL, updated_at BIGINT, PRIMARY KEY (base_asset, provider))` — *(v1.2 §16)* map base asset → ID token trên provider ngoài; ưu tiên contract/chain từ Alpha/spot để tránh nhầm ticker; ambiguous/unmatched thì **không bịa**, đánh dấu missing.
- `external_snapshot (id BIGINT AUTO_INCREMENT PRIMARY KEY, signal_id BIGINT NOT NULL, symbol VARCHAR(24) NOT NULL, base_asset VARCHAR(24) NOT NULL, fetched_at BIGINT NOT NULL, provider VARCHAR(24) NOT NULL, match_status VARCHAR(16) NOT NULL, summary JSON NULL, venues JSON NULL, dex_pools JSON NULL, risk_metrics JSON NULL, missing_data JSON NULL, raw JSON NULL, UNIQUE KEY uq_ext_signal_provider (signal_id, provider), INDEX idx_ext_base_time (base_asset, fetched_at))` — snapshot ngoài chỉ tạo cho signal/coin đã đạt điều kiện; lưu nguồn + thời điểm + stale/missing; không ảnh hưởng alert.
- `signal_analysis (signal_id BIGINT PRIMARY KEY, created_at BIGINT NOT NULL, provider VARCHAR(24), model VARCHAR(64), prompt_version VARCHAR(24), input_hash VARCHAR(64), risk_level ENUM('LOW','MEDIUM','HIGH','UNKNOWN'), risk_score DOUBLE NULL, summary TEXT, reasons JSON NULL, missing_data JSON NULL, raw JSON NULL, status ENUM('DONE','FAILED','SKIPPED'), latency_ms INT NULL, cost_usd DOUBLE NULL)` — *(v1.2 §16, tùy chọn)* kết quả phân tích AI/rule trên snapshot external + metrics Binance; lưu version/input_hash để tái lập; không được sửa signal/alert/paper/outcome.
- `coin_mapping (base_asset PK, normalized_base VARCHAR(24), token_source ENUM('alpha','spot','manual'), token_ref VARCHAR(80), chain_id, contract_address, contract_multiplier DOUBLE NOT NULL DEFAULT 1, note, updated_at)` — cache map tới nguồn Binance (Alpha/spot), **hệ số hợp đồng 1000/1.000.000** (1INCH/0G/2Z/4 giữ hệ số 1), sửa tay khi trùng symbol/thiếu; là nguồn cho `symbols.token_source/token_ref/mcap_price_source`.
- `token_info_cache (source ENUM('alpha_list','asset_products') PK, fetched_at BIGINT, ok TINYINT, error TEXT, payload JSON NULL, payload_meta JSON)` — lưu thời điểm fetch/lỗi + **payload thô/normalized snapshot** để restart vẫn map được khi BAPI tạm lỗi (không chỉ metadata).
- `job_runs (job VARCHAR(32) PRIMARY KEY, last_ok_at BIGINT, last_error TEXT, meta JSON)` — health check nội bộ cho `/api/healthz`.
- *(Tùy chọn — chỉ khi bật read-only key)* `my_trades (trade_id BIGINT PRIMARY KEY, symbol VARCHAR(24), side VARCHAR(8), price DOUBLE, qty DOUBLE, quote_qty DOUBLE, realized_pnl DOUBLE, commission DOUBLE, time BIGINT, order_id BIGINT, raw JSON)` — fill thật từ `userTrades` để đối chiếu signal/paper; không lưu API key trong DB.

### 9.3 Dung lượng, retention & backup
- Ước tính: 300 coin × 1.440 nến/ngày ≈ 432k dòng/ngày ≈ 60–100 MB/ngày (kể cả index) → 30 ngày ~2–3 GB; 60 ngày ~4–6 GB. Đĩa 40 GB đủ nếu backup không nhân bản toàn bộ `klines_1m` quá nhiều bản.
- Retention: giữ `klines_1m` **45–60 ngày** (config), mỗi ngày 03:30 VN xóa nến cũ hơn (DELETE theo batch để tránh khóa bảng). Signals/paper/notifications giữ vĩnh viễn (rất nhỏ).
- Partition theo tháng cho `klines_1m` là tùy chọn nâng cấp; v1 dùng index + DELETE theo đợt đủ tốt.
- Backup: cron `mysqldump --single-transaction --gzip` hằng ngày 03:00 VN ra `/backups` (volume/host), giữ 7 bản. Backup **bắt buộc** các bảng nhỏ `signals`, `paper_trades`, `notifications`, `symbols`, `coin_mapping`, `app_settings`, `api_state`, `external_asset_map`, `external_snapshot`, `signal_analysis` (dump riêng để nhẹ, luôn giữ đủ 7 bản); backup `klines_1m` là tùy chọn (nếu dump cả DB phải kiểm tra dung lượng 7 bản). Restore đã test 1 lần.
- Retention bổ sung (v1.2): `signal_near_misses` 30 ngày (DELETE batch); `external_snapshot`/`signal_analysis` giữ cùng signals (nhỏ); cache external raw có thể nén/giới hạn kích thước payload (chỉ lưu phần đã chuẩn hóa + raw tối đa ~100KB/provider/signal).

---

## 10. CẤU HÌNH THAM SỐ (mặc định đề xuất)

Tất cả tham số đặt trong `.env` (mặc định) và/hoặc sửa qua `/settings` (lưu `app_settings`, hot-reload mỗi 10s). Validate khoảng khi lưu.

### 10.1 Universe & market cap
| Tham số | Mặc định | Ghi chú |
|---|---|---|
| `MCAP_MIN_USD` | 1,000,000 | Biên dưới |
| `MCAP_MAX_USD` | 500,000,000 | Biên trên |
| `MCAP_HYSTERESIS_PCT` | 20 | Coin mới vào 1M–500M; coin đã ở CORE ra nếu 2 lần liên tiếp <0.8M hoặc >600M (và qv24 <0.8×MIN_QV24 nếu bật lọc) |
| `MIN_QV24_USD` | 1,000,000 | Lọc coin chết; 0 = tắt |
| `TOKEN_INFO_REFRESH_MIN` | 180 | Refresh Alpha token list + spot supply (Binance web BAPI), cache DB; 60–360 phút |
| `USE_OI_PROXY_FOR_UNKNOWN` | false | Bật pool `UNKNOWN_WATCH` cho coin thiếu supply theo OI notional/QV (không phải mcap) |
| `OI_PROXY_MIN_USD` / `OI_PROXY_MAX_USD` | 300,000 / 30,000,000 | Dải OI notional cho pool UNKNOWN_WATCH khi bật proxy |
| `ALERT_UNKNOWN_MCAP` | false | Chỉ có tác dụng khi coin nằm trong UNKNOWN_WATCH; mặc định không alert coin thiếu mcap |
| `ENABLE_PRIVATE_ACCOUNT` | false | Bật module My Account (chỉ khi điền key read-only) |
| `PRIVATE_API_POLL_SEC` | 20 | Poll các endpoint GET tài khoản khi bật module trên (trừ chung ngân sách weight/phút) |
| `BINANCE_API_KEY` / `BINANCE_API_SECRET` | (trống) | Chỉ read-only, IP whitelist VPS, tắt giao dịch/chuyển/rút tiền; chỉ trong `.env` |
| `TELEGRAM_CHAT_ID`, `TELEGRAM_BOT_TOKEN` | (bí mật) | Trong `.env` (thống nhất một tên, không dùng `ALERT_CHAT_ID`) |

### 10.2 Polling & rate limit
| Tham số | Mặc định | Ghi chú |
|---|---|---|
| `REST_WEIGHT_BUDGET_PER_MIN` | 1100 | ~46% của 2400; tổng cứng cho mọi request `fapi`; **= PROD + RESERVE + ADHOC** |
| `PROD_WEIGHT_BUDGET_PER_MIN` | 700 | Poll định kỳ production (COLD/WARM/HOT + ticker + amortized + account periodic); poll không được vượt, không ăn reserve |
| `REST_RESERVE_WEIGHT_PER_MIN` | 100 | Dự phòng cho retry 5xx/timeout, reconcile HOT/ARMED/OPEN, account burst, khẩn cấp; poll định kỳ và ad-hoc không được ăn vào |
| `ADHOC_WEIGHT_BUDGET_PER_MIN` | 300 | Backfill warmup/ad-hoc/scan; chỉ dùng phần còn trống sau production + reserve; dừng job mới khi production+reserve >70% tổng (770/phút) |
| `ADHOC_MAX_WEIGHT_PER_RUN` | 600 | Khuyến nghị/giới hạn cho một run scan; với 300/phút → run tối thiểu ~2 phút; chia batch, không chạy song song |
| `BAN_COOLDOWN_EXTRA_SEC` | 60 | Cộng thêm sau `retry-after` khi 418 |
| `BAN_MAX_WAIT_MIN` | 60 | Trần thời gian chờ local khi 418 (bao gồm tái phạm ×2) |
| `RATE_LIMIT_JITTER_SEC` | 5 | Jitter tối đa cho 429; 418 cộng thêm `BAN_COOLDOWN_EXTRA_SEC` |
| `RESUME_AFTER_BAN_FACTOR` | 0.5 | Tốc độ sau ban (50% tổng ngân sách = 550 weight/phút) |
| `RESUME_RAMP_MIN` | 10 | Thời gian chạy chậm sau ban (phút); lưu `ramp_until` DB |
| `REST_MAX_CONCURRENCY` | 8 | Số request đồng thời tối đa; sau ban giảm còn 1 đến hết ramp |
| `POLL_COLD_SEC` | 60 | Canh sau khi nến đóng (lệch pha :02–:25); có thể giãn 90–120s + `limit=5` khi nghẽn |
| `POLL_WARM_SEC` | 15 | WARM nếu biến động/vol vượt ngưỡng |
| `POLL_HOT_SEC` | 5 | HOT sau signal; **luôn giữ 5s cho trade ARMED/OPEN** |
| `WARM_CHG_15M_PCT` | 1.5 | Ngưỡng vào WARM |
| `WARM_VOL_15M_X` | 3.0 | Ngưỡng vào WARM |
| `HOT_TTL_MIN` | 30 | HOT do signal/threshold kéo dài bao lâu; không áp dụng cho trade ARMED/OPEN (giữ tới khi đóng/EXPIRED) |
| `B_CONFIRM_MAX_LAG_SEC` | 30 | B chỉ xác nhận nến vừa đóng trong ngưỡng này; quá hạn → EXPIRED/MISSED_DATA |
| `BACKFILL_MINUTES` | 240 | Số nến 1m đã đóng backfill khi coin mới vào universe (lấy `limit=241`, bỏ nến đang chạy) |
| `WS_RECONNECT_MAX_SEC` | 30 | Backoff |
| `WS_STALE_SEC` | 60 | Không có message → reconnect/health đỏ |

### 10.3 Tín hiệu
| Tham số | Mặc định | Ghi chú |
|---|---|---|
| `SIG_CHG_5M_MIN_PCT` | 4.0 | +4% trong 5 phút |
| `SIG_VOL_RATIO_5M_MIN` | 10.0 | KL 5m / (5×median 60') |
| `SIG_TAKER_BUY_5M_MIN` | 0.65 | Taker buy quote / tổng |
| `SIG_MIN_QV_5M_USD` | 30,000 | Sàn KL đẩy |
| `SIG_COOLDOWN_MIN` | **120** | /symbol; tính giữa hai `trigger_time` (close time), không dùng `now` |
| `SIG_MAX_LEG_MIN` | **120** | Chỉ alert nếu `(trigger_time − leg_start_at)/60000 ≤ 120`; không có cận dưới leg |
| `SIG_LEG_LOOKBACK_MIN` | 240 | Số nến đã đóng trong cửa sổ dò nền, **gồm nến kích hoạt** `[t−239..t]` |
| `SIG_LEG_BASE_BAND_PCT` | 2.0 | "Còn trong nền" = low ≤ base_low × 1.02; `leg_start_at` = open_time nến muộn nhất thỏa |
| `SIG_MIN_LEG_GAIN_PCT` | 5.0 | Tổng tăng từ nền tối thiểu (0 = tắt), so với `base_low` |
| `SIG_REQUIRE_NEW_LEG` | true | `leg_start_at >= last_signal_time` (nền/leg mở sau hoặc đúng lúc đóng signal trước) |
| `SIG_MAX_LATENCY_SEC` | 120 | Chỉ phát signal mới khi nến đóng được xử lý trong ngưỡng này; nến lỡ quá hạn không tạo signal/alert/paper hồi tố (B-confirm dùng `B_CONFIRM_MAX_LAG_SEC`) |
| `SIG_EXTENDED_24H_PCT` | 40 | Cờ `extended` nếu chg_24h ≥ ngưỡng (điểm phần trăm) |
| `SIG_MAX_ALERTS_PER_HOUR` | 20 | Toàn hệ thống, theo thứ tự thời gian; vượt thì vẫn lưu signal nhưng `alert_status=SUPPRESSED_CAP` |
| `SIG_MIN_SCORE_TO_ALERT` | 0 | 0 = chỉ cần đủ các điều kiện trên |
| `FLAG_FUNDING_NEG` | −0.2% | Cờ cảnh báo funding âm (đọc là −0.2 điểm %, code đổi thành −0.002) |
| `FLAG_BASIS_NEG` | −3% | Cờ cảnh báo perp discount (điểm %) |

### 10.4 Outcome & paper
| Tham số | Mặc định | Ghi chú |
|---|---|---|
| `OUTCOME_HORIZON_MIN` | 120 | **Hằng số cố định v1 (không sửa nóng)**: đỉnh/đáy/returns/label chỉ dùng nến sau signal tới `trigger_time + 120'`; không theo dõi sau đó |
| `OUTCOME_UP_PCT` | 5 | did_up (điểm phần trăm) |
| `OUTCOME_DUMP_PCT` | 5 | max DD từ đỉnh (điểm phần trăm, so ≤ −5) |
| `OUTCOME_DUMP_BELOW_ENTRY_PCT` | 2 | đáy phải dưới trigger ≥2% (điểm phần trăm) |
| `PAPER_NOTIONAL_USD` | 100 | Mỗi lệnh; `qty = notional / entry_price` |
| `PAPER_FEE_RATE` | 0.0005 | Mỗi chiều (taker), tính trên notional từng chiều |
| `PAPER_SLIPPAGE_RATE` | 0.0010 | Mỗi chiều, đưa vào entry_price/exit_price; thống kê thêm 0.25%/0.5% recompute từ ref prices |
| `PAPER_TP_PCT` | 5.0 | TP = entry_price × (1 − 5%) |
| `PAPER_MAX_HOLD_MIN` | 60 | Timeout từ `opened_at` (A; B cũng bị chặn bởi hard timeout) |
| `PAPER_HARD_TIMEOUT_FROM_SIGNAL_MIN` | **120** | Cứng cho cả A/B: tính từ `trigger_time`, không giữ quá 2h |
| `A_STOP_BUFFER_PCT` | 1.0 | Stop = high_5m × 1.01 |
| `B_ARM_MIN` | **90** | Chờ xả xác nhận tính từ `trigger_time` |
| `B_DRAWDOWN_PCT` | 2.0 | close/peak_ref − 1 ≤ −2% |
| `B_TAKER_BUY_3M_MAX` | 0.45 | Xả xác nhận |
| `B_STOP_BUFFER_PCT` | 0.5 | Stop = peak_ref × 1.005 |
| `PAPER_MAX_OPEN_PER_STRATEGY` | **0** | 0 = không giới hạn (mỗi signal đều có A/B để đo đủ mẫu). Nếu đặt >0: signal vượt cap vẫn lưu, không tạo trade, báo cáo riêng số bị bỏ |

### 10.5 Thông báo
| Tham số | Mặc định | Ghi chú |
|---|---|---|
| `TG_NOTIFY_PUMP` | true | Alert PUMP |
| `TG_NOTIFY_DUMP_CONFIRM` | true | Alert B xác nhận xả |
| `TG_NOTIFY_PAPER` | false | Vào/thoát paper |
| `TG_NOTIFY_OUTCOME` | false | Kết quả sau 120' |
| `TG_DAILY_DIGEST` | true | Digest 07:05 VN |
| `TG_DAILY_AT_VN` | 07:05 | Giờ VN |
| `TG_MAX_MSG_PER_SEC` | 1 | Tuần tự mỗi chat |
| `TG_ALERT_TTL_SEC` | 600 | PUMP/DUMP_CONFIRM quá hạn thì `EXPIRED`, không gửi muộn |
| `TG_NOTIFY_SYSTEM` | true | Cảnh báo hệ thống (418/WS chết/api_state block) |
| `TG_NOTIFY_ANALYSIS` | false | Tin follow-up “phân tích đa sàn/AI đã sẵn sàng” (không thay tin PUMP) |

### 10.6 Enrichment đa sàn & AI (§16, tùy chọn — không ảnh hưởng alert)
| Tham số | Mặc định | Ghi chú |
|---|---|---|
| `ENABLE_SIGNAL_CONTEXT` | true | Bật lớp enrichment sau tín hiệu (không chặn alert); nếu tắt thì bỏ qua hoàn toàn |
| `EXTERNAL_DATA_ENABLED` | true | Cho phép gọi API đa sàn/DEX; tắt → chỉ dùng metrics Binance |
| `EXTERNAL_PROVIDER_ORDER` | `coinpaprika,dexscreener` | Thứ tự adapter ưu tiên; provider lỗi → thử provider kế tiếp/cache cũ |
| `EXTERNAL_TIMEOUT_SEC` | 10 | Timeout mỗi request ngoài |
| `EXTERNAL_CACHE_MIN` | 30 | Cache snapshot theo `base_asset` (tái dùng nếu nhiều signal cùng coin); cờ stale nếu quá hạn |
| `EXTERNAL_MAX_REQUESTS_PER_MIN` | 30 | Limiter riêng cho API ngoài (không tính vào ngân sách `fapi`) |
| `EXTERNAL_CONTEXT_RETENTION_DAYS` | 90 | Retention snapshot/analysis (backup giữ cùng signals) |
| `COINPAPRIKA_API_KEY` | (trống) | Tùy chọn; free tier 20k calls/tháng, keyless cũng dùng được theo chính sách hiện hành |
| `COINGECKO_API_KEY` | (trống) | Tùy chọn; lưu ý endpoint tickers có thể yêu cầu gói Analyst — kiểm tra tại thời điểm code |
| `DEXSCREENER_API_KEY` | (trống) | Không bắt buộc (public API keyless, ~300 req/phút; vẫn tự giới hạn) |
| `ENABLE_AI_ANALYSIS` | false (`.env` người dùng: true) | Bật lớp phân tích AI sau tín hiệu (chỉ đọc snapshot + metrics; không sửa alert/paper); tắt/không có key → `SKIPPED` |
| `AI_PROVIDER` | `opencode-go` | Provider: `opencode-go` = OpenCode Go (OpenAI Chat Completions tương thích). Không phải provider free-tier (free-tier chỉ dùng trong OpenCode) |
| `AI_BASE_URL` | `https://opencode.ai/inference/go` | Base URL Go; client gọi thêm `/openai/v1/chat/completions`. Pay-as-you-go dùng `https://opencode.ai/inference` |
| `AI_MODEL` | `deepseek-v4.1-flash` | Model ID trên Go (có thể đổi `deepseek-v4-pro`, `kimi-k3`, `glm-5.3`…; xem `GET /inference/go/v1/models`) |
| `AI_API_KEY` | (trống trong `.env.example`; `.env` local đã điền key `opencode-go` hiện có) | Key `oc_sk_...` (personal/service key OpenCode Console, hoặc key provider `opencode-go` trong `~/.local/share/opencode/auth.json`); secret chỉ trong `.env` (quyền 600), không log/gửi browser/commit |
| `AI_TIMEOUT_SEC` | 20 | Timeout gọi AI; quá hạn → `FAILED`, không ảnh hưởng alert |
| `AI_MAX_CALLS_PER_DAY` | 100 | Giới hạn chi phí/quota Go; chỉ gọi cho signal/refresh, không gọi toàn universe; lưu đếm ngày |
| `AI_PROMPT_VERSION` | v1 | Lưu cùng kết quả để tái lập; tăng version khi đổi prompt/schema |

---

## 11. DOCKER, TRIỂN KHAI & VẬN HÀNH

### 11.1 Docker Compose (mẫu)

```yaml
# docker-compose.yml
services:
  mysql:
    image: mysql:8.4
    restart: unless-stopped
    environment:
      MYSQL_DATABASE: pumpshort
      MYSQL_USER: app
      MYSQL_PASSWORD: ${MYSQL_PASSWORD}
      MYSQL_ROOT_PASSWORD: ${MYSQL_ROOT_PASSWORD}
      TZ: UTC
    command: >
      --character-set-server=utf8mb4
      --collation-server=utf8mb4_0900_ai_ci
      --max-connections=100
    volumes:
      - mysql_data:/var/lib/mysql
      - ./sql:/docker-entrypoint-initdb.d:ro
    healthcheck:
      test: ["CMD-SHELL", "mysqladmin ping -h 127.0.0.1 -uroot -p$$MYSQL_ROOT_PASSWORD --silent"]
      interval: 10s
      timeout: 5s
      retries: 12
    # KHONG map port 3306 ra host

  app:
    build: .
    restart: unless-stopped
    env_file: .env
    environment:
      TZ: UTC
      DATABASE_URL: mysql+aiomysql://app:${MYSQL_PASSWORD}@mysql:3306/pumpshort?charset=utf8mb4
    depends_on:
      mysql:
        condition: service_healthy
    ports:
      - "8080:8080"          # đặt sau firewall/VPN/basic auth; cần HTTPS thì thêm Caddy phía trước
    healthcheck:
      test: ["CMD", "python", "-c", "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8080/api/healthz',timeout=3)"]
      interval: 30s
      timeout: 5s
      retries: 3
      start_period: 20s
    logging:
      driver: json-file
      options: { max-size: "10m", max-file: "3" }

volumes:
  mysql_data:
```

**Dockerfile (mẫu):**

```dockerfile
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends tzdata curl && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
EXPOSE 8080
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080", "--workers", "1"]
```

`requirements.txt` gợi ý: `fastapi`, `uvicorn[standard]`, `sqlalchemy[asyncio]`, `aiomysql`, `httpx`, `websockets`, `pydantic-settings`, `jinja2`, `python-multipart` (cho form settings), `cryptography` (nếu cần auth MySQL 8), `pytest`, `pytest-asyncio` (dev).

### 11.2 Cấu trúc thư mục dự án

```
pump-short-radar/
├── docker-compose.yml
├── Dockerfile
├── .env.example
├── .gitignore
├── requirements.txt
├── README.md
├── sql/
│   ├── 001_schema.sql
│   ├── 002_api_state.sql
│   └── 003_contract_address_len.sql
├── app/
│   ├── main.py                 # FastAPI lifespan: start/stop background tasks
│   ├── config.py               # pydantic-settings + load app_settings từ DB
│   ├── db.py                   # engine, session, init
│   ├── models.py               # SQLAlchemy models (khớp schema)
│   ├── binance/
│   │   ├── rest.py             # gateway REST duy nhất: retry + đọc header weight + api_state blocked/ramp
│   │   ├── ws.py               # !markPrice@arr@1s + hot streams + reconnect
│   │   ├── ratelimit.py        # token bucket weight/phút (prod/reserve/adhoc) + concurrency + 429/418 state
│   │   └── guard.py            # allowlist endpoint GET tài khoản; chặn POST/DELETE (khi bật My Account)
│   ├── services/
│   │   ├── universe.py         # exchangeInfo, ticker24h, market cap, hysteresis
│   │   ├── token_info.py       # Alpha list + spot supply (Binance web BAPI) → market cap
│   │   ├── poller.py           # scheduler COLD/WARM/HOT, upsert klines
│   │   ├── indicators.py       # hàm thuần: chg, median, vol ratio, taker, leg, score
│   │   ├── signals.py          # luật PUMP, cooldown, tạo signal + notification, near-miss log
│   │   ├── outcomes.py         # cập nhật đỉnh/đáy/label
│   │   ├── paper.py            # A/B state machine, fills, phí, PnL
│   │   ├── telegram.py         # outbox worker + format message
│   │   ├── stats.py            # query tổng hợp cho /stats, /paper/summary
│   │   ├── external_data.py    # (§16) adapter đa sàn/DEX → external_snapshot (không ảnh hưởng alert)
│   │   ├── analysis.py         # (§16) risk score + AI brief có cấu trúc, lưu signal_analysis
│   │   ├── account.py          # (tùy chọn) đọc vị thế/số dư/fill thật qua read-only key
│   │   └── housekeeping.py     # xóa nến cũ, daily digest, job heartbeats
│   ├── api/
│   │   ├── routes.py           # REST endpoints
│   │   └── ui_ws.py            # /ws/live pusher
│   ├── tools/
│   │   └── scan.py             # (ad-hoc) chỉ gọi qua app.binance.rest; tự tính weight/ETA & check api_state
│   ├── web/
│   │   ├── templates/ (base, dashboard, signals, paper, stats, settings)
│   │   └── static/ (app.js, app.css, lightweight-charts.standalone.production.js)
│   └── tests/
│       ├── test_indicators.py
│       ├── test_universe.py        # underlyingType, multiplier 1000/1M, hysteresis, unknown pool
│       ├── test_leg.py
│       ├── test_signals.py
│       ├── test_outcomes.py
│       ├── test_paper.py
│       ├── test_ratelimit.py
│       ├── test_token_info.py
│       ├── test_external_data.py    # (§16) parse/normalize, mapping, cache/stale, lỗi provider
│       ├── test_analysis.py         # (§16) schema risk score/AI, fail-open, không đổi signal/alert
│       ├── test_account_guard.py   # chặn endpoint không phải GET tài khoản
│       └── test_telegram_format.py
└── ops/
    ├── backup.sh
    └── restore.md
```

### 11.3 VPS & vận hành
- **VPS tối thiểu:** 2 vCPU, 2–4 GB RAM, 30–40 GB SSD, Ubuntu 24.04 LTS, Docker + Compose plugin. Đặt ở khu vực truy cập được Binance API/WS (test trước: `curl https://fapi.binance.com/fapi/v1/time` không bị 451 — chỉ khi chưa có code/gateway; sau khi có app, mọi test qua Gateway). Bật NTP (UTC).
- **Khởi chạy:** `cp .env.example .env` → điền mật khẩu MySQL, token Telegram, chat id, basic auth → `docker compose up -d --build`. Kiểm tra `docker compose logs -f app`, mở `http://<ip>:8080`. **Không bắt buộc điền API key Binance**; để trống `BINANCE_API_KEY/SECRET` và `ENABLE_PRIVATE_ACCOUNT=false` thì radar chạy bình thường bằng dữ liệu công khai.
- **API key read-only (tùy chọn):** nếu bật My Account, tạo key Binance chỉ quyền đọc (tắt giao dịch/chuyển/rút tiền), whitelist IP VPS, điền `.env`, đặt `ENABLE_PRIVATE_ACCOUNT=true`. Không log key; không gọi endpoint đặt/hủy lệnh/chuyển tiền; allowlist GET tài khoản trong code.
- **Cập nhật:** `git pull` (hoặc copy code) → `docker compose up -d --build`; migration đơn giản bằng `ALTER TABLE` thủ công hoặc script `sql/00x_*.sql`; giữ volume MySQL.
- **Bảo mật:** Basic auth web; token Telegram chỉ trong `.env` (quyền file 600); không publish cổng MySQL; VPS firewall chỉ mở 80/443/8080 (tốt nhất là Tailscale/WireGuard hoặc Cloudflare Tunnel + HTTPS để xem trên điện thoại). Không commit `.env`, dữ liệu, backup.
- **Backup:** cron host gọi `docker compose exec -T -e MYSQL_PWD="$MYSQL_PASSWORD" mysql mysqldump --single-transaction --no-tablespaces -uapp pumpshort signals paper_trades notifications symbols coin_mapping app_settings | gzip > backup-$(date +%F).sql.gz` hằng ngày (không để mật khẩu trong lịch sử lệnh/`ps`; dùng file env quyền 600 hoặc `--defaults-extra-file`); giữ 7 bản; test restore 1 lần trước khi chạy paper dài ngày.
- **Rate-limit vận hành (v1.2):** mọi script ad-hoc/backfill phải chạy qua `app.binance.rest`/`tools/scan.py` (§4.8); cấm gọi `fapi` trực tiếp bằng curl/requests/httpx; `api_state.blocked_until` hiển thị trên `/api/healthz` và `/settings`; nếu bị 418, chờ đúng thời gian, không thử lại liên tục; ad-hoc tự dừng khi production+reserve >770 weight/phút.
- **Health & log:** `/api/healthz` kiểm tra: WS age < 60s; poller có nến mới trong 3 phút cho ít nhất vài symbol HOT/WARM; không job nào lỗi > 5 phút; Telegram queue không kẹt > 5 phút (không tính message đã EXPIRED); **`api_state` (nếu đang bị ban → đỏ + thời gian còn lại, `ramp_until`)**; trạng thái job enrichment external (§16) nhưng lỗi enrichment không làm health đỏ (chỉ cảnh báo riêng). Log JSON ra stdout, `docker compose logs` để xem. Có thể thêm cảnh báo Telegram khi WS chết > 5 phút hoặc khi bị 418 (`TG_NOTIFY_SYSTEM`).

---

## 12. KẾ HOẠCH TRIỂN KHAI, KIỂM THỬ, NGHIỆM THU

### 12.1 Phân giai đoạn (ước tính 5–7 ngày công)

| Phase | Nội dung | Deliverable / DoD |
|---|---|---|
| **P0 – Khung (0.5 ngày)** | Repo, Dockerfile, docker-compose, `.env.example`, schema SQL, kết nối DB, `/api/healthz`, auth basic | `docker compose up` chạy được; health xanh; MySQL tự init schema |
| **P1 – Dữ liệu (1.5 ngày)** | Universe từ Binance (exchangeInfo + `underlyingType=COIN` + ticker24h), market cap từ Binance web (Alpha + spot supply `cs`, hệ số 1000/1M, giá spot/Alpha), mapping + hysteresis, **Gateway RateLimiter + `api_state` (migration `sql/002_*.sql`)**, kline poller 3 tầng, WS `!markPrice@arr@1s`, backfill 240 nến đã đóng, lưu `klines_1m`, `symbols`, `coin_mapping`, `token_info_cache`, `collector_state`; chuyển P0 connectivity `/time` qua Gateway/respect blocked; cập nhật `.env.example`/config/test cho bộ tham số rate-limit mới | Sau 24h: universe CORE đúng mcap 1–500M (≥90% coin map được, còn lại `unknown_mcap`); ~250–300 coin có nến 1m đều; không có 429/418; WS reconnect tự động; kiểm tra 1000PEPE/1MBABYDOGE không bị sai mcap; web `/api/symbols` & `/api/live` trả dữ liệu đúng; `api_state` chặn được mọi request khi ban |
| **P2 – Tín hiệu + Telegram + Dashboard (1.5 ngày)** | Indicators (gồm leg 240 nến, trigger_time = close time), signal engine (3 điều kiện sức mua + leg ≤120' + không trùng leg + cooldown theo trigger_time), score, notifications outbox (dedupe_key, TTL) → Telegram, `/ws/live`, Dashboard realtime + chart modal cơ bản; **ghi `signal_near_misses` (không alert/paper)** để theo dõi ngưỡng (PRL taker 0.64 bị bỏ có chủ ý) | Đủ điều kiện → có signal trong bảng + tin Telegram; coin có leg >120' bị loại (state DÀI); signal không lấy high/low nến trigger làm outcome; replay fixture 5 cú ra tín hiệu đúng cửa sổ; không trùng khi restart |
| **P3 – Outcome + Paper + Stats (1.5–2 ngày)** | Outcome tracker (120m, chỉ nến sau trigger, INCOMPLETE nếu thiếu dữ liệu), paper A/B (state machine, raw/effective prices, phí/slippage không trùng, funding theo lịch symbol), trang Signals/Paper/Stats/Settings, reconciliation sau restart. *(Tùy chọn, có thể làm sau v1: My Account read-only + `my_trades`.)* | Mở/đóng paper đúng luật; B ARMED luôn HOT; restart giữa chừng vẫn khớp đúng, không retro-entry B; stats hiển thị đủ KPI; test unit xanh |
| **P4 – Hardening & soak (1 ngày)** | Test tải nhẹ, kiểm tra rate-limit thực tế (429/418, api_state, ramp, ad-hoc), log, backup, runbook, tinh chỉnh cảnh báo | Chạy liên tục 48–72h không crash/rò RAM; alert latency (từ `trigger_time` = lúc nến đóng → Telegram) p95 ≤ 20 giây với HOT/WARM, ≤ 90 giây với COLD; không lỗi 429/418; backup/restore OK |
| **P5 – Chạy paper (3–4 tuần, kéo dài nếu chưa đủ mẫu)** | Để hệ thống chạy thật, mỗi tuần xem Stats, ghi chú các tín hiệu bạn vào lệnh thật (nếu muốn đối chiếu) | Tối thiểu 3–4 tuần **và** đủ mẫu theo mục 13 (≥100 A closed, ≥30 B closed); chưa đủ thì kéo dài, chỉ báo cáo sơ bộ; báo cáo quyết định (mục 13) |
| **P6 – Enrichment đa sàn & AI (1–2 ngày, sau v1 hoặc song song P4)** | Adapter ngoài cho **chỉ signal/coin đạt điều kiện** (§16): CoinPaprika/DexScreener (+ tùy chọn CoinGecko/CMC nếu có key/gói), chuẩn hóa cơ cấu volume theo sàn, DEX liquidity, token risk; bảng `external_asset_map`/`external_snapshot`/`signal_analysis`; tab “Phân tích đa sàn” trên web + `/api/signals/{id}/context`; risk score tất định + AI brief tùy chọn (tắt mặc định) | 1 signal → có snapshot đa sàn trong vài giây; lỗi/timeout provider không chặn alert; mapping sai/ambiguous → `missing`, không bịa; AI không sửa alert/paper/outcome; test parser/cache/fallback xanh |

### 12.2 Kiểm thử bắt buộc

**Unit tests (pytest):**
- `test_indicators.py`: chg_5m, median 60 nến loại 5 nến cuối, vol_ratio, taker_buy, score clamp 0..100 (số cụ thể đã tính tay); `base_qv_1m=0` hoặc `qv_5m=0` → không đủ điều kiện, không chia 0.
- `test_universe.py`: loại `underlyingType=INDEX`; 1000PEPE/1MBABYDOGE/1000000MOG dùng đúng hệ số; 1INCH/0G/2Z/4 giữ nguyên; giá mcap dùng spot/Alpha trước, fallback mark/hệ số; hysteresis chỉ loại sau 2 lần liên tiếp ngoài biên rộng; coin mới phải trong 1M–500M; unknown không vào CORE; OI proxy không thỏa điều kiện mcap.
- `test_signals.py`: thỏa đúng điều kiện → 1 signal; thiếu 1 → không; **leg >120' → không signal (DÀI)**; cooldown 120' tính giữa hai `trigger_time` (không phụ thuộc `now`); `leg_start_at == last_signal_time` (nền mở đúng lúc đóng signal trước) được phép, `<` bị chặn; unique `(symbol, trigger_time)`; cap 20/giờ theo thứ tự thời gian chỉ chặn alert (`alert_status=SUPPRESSED_CAP`) không chặn lưu signal/paper; không phát signal khi lag > `SIG_MAX_LATENCY_SEC`.
- `test_leg.py`: cửa sổ 240 nến gồm nến tín hiệu; `leg_duration_min = (trigger_time − leg_start_at)/60000` cộng đúng 1 phút cho nến tín hiệu; coin đi ngang 12h rồi bật +6%/5m → leg ngắn, pass; coin grind +1%/10m suốt 4h rồi có nến +4%/5m → `leg_duration_min > 120`, bị loại; coin bơm 4h có nhịp nghỉ 2h tạo nền mới → chỉ báo lại khi đủ cooldown 120' + leg mới; leg 23' vẫn pass (không có cận dưới 30').
- `test_outcomes.py`: các nhãn XA / BAY_TIEP / VUA_LEN_VUA_XA / DI_NGANG với chuỗi nến dựng sẵn; **high/low nến kích hoạt không được tính** (wick trước tín hiệu không tạo `did_up`); chỉ dùng close[t+k] cho ret; đỉnh rồi đáy sau đỉnh; low cùng nến đỉnh không được tính là trough sau đỉnh; đỉnh ở nến cuối → max_dd=0, không XA giả; thiếu dữ liệu → PENDING, quá 240' vẫn thiếu → INCOMPLETE; **xả chỉ xảy ra sau 120' → KHÔNG phải XA (BAY_TIEP/DI_NGANG)**; `dump_duration_min`/`time_to_peak_min` tính đúng theo close time.
- `test_paper.py`: entry/exit hiệu dụng = ref ± slippage; PnL net **không trừ slippage hai lần** (case tính tay với $100, phí 0.05%, slip 0.10%), funding sign (short nhận khi rate dương, trả khi âm); đổi slippage 0.25% recompute đúng từ ref prices; cùng nến chạm cả SL & TP → SL; gap vượt SL khớp open; gap dưới TP khớp open; A timeout khớp close nến `t+60`; **B xác nhận phút 80 → hard timeout ở trigger_time+120' (chỉ còn 40'); B arm quá 90' → EXPIRED; không trade nào giữ sau trigger_time+120'**; B xác nhận đúng điều kiện và không dùng high/low tương lai; B lỡ nến xác nhận do downtime quá `B_CONFIRM_MAX_LAG_SEC` → EXPIRED/MISSED_DATA, không vào hồi tố; funding theo lịch 1h/4h/8h + T; không mở trùng strategy/signal; cap max open (nếu bật) báo skipped riêng.
- `test_ratelimit.py`: token bucket không vượt ngân sách (gồm account); phân bổ prod 700 + reserve 100 + adhoc 300; reserve 100 không bị poll thường/ad-hoc ăn; 429 đọc `Retry-After`, ghi `api_state` (dùng chung), không retry ngay; 418 ưu tiên `retry-after`, thiếu header fallback 2→5→15→30 phút, ghi `blocked_until`, không thử sớm; tái phạm trong 24h nhân đôi; sau ban 50% trong 10 phút; restart khi đang ban vẫn tôn trọng `blocked_until`; DB lỗi → fail-closed; process thứ hai (script) thấy blocked; ưu tiên ARMED/OPEN khi budget cạn; header weight lệch local lấy max.
- `test_signals.py` bổ sung: near-miss PRL `taker=0.64` **không** tạo signal/alert/paper nhưng ghi nhận `signal_near_misses` (nếu bật) đúng reason; không nới ngưỡng 0.65.
- `test_account_guard.py`: HTTP client tài khoản chặn mọi request POST/DELETE hoặc endpoint không nằm trong allowlist GET tài khoản; request tài khoản đi qua cùng limiter.
- `test_telegram_format.py`: message đúng cấu trúc, escape HTML, không vượt 4096 ký tự; `dedupe_key` unique; tin quá `expires_at` → EXPIRED, không gửi; cap không hồi tố.
- `test_external_data.py` (§16): parse/normalize fixture CoinPaprika (`/coins/{id}/markets`) và DexScreener (pairs) → `venue_breakdown`/`summary` (share Binance, top-1 venue, HHI, DEX liquidity); symbol trùng ticker nhưng khác contract → `ambiguous`, không match bừa; provider 429/timeout → dùng cache/stale hoặc `missing_data`, không exception chết task; cache theo base_asset; chỉ chạy cho signal (không fetch toàn universe).
- `test_analysis.py` (§16): risk score tất định từ fixture (Binance + external); AI tắt mặc định → `SKIPPED`; AI timeout/JSON lỗi → `FAILED` không ảnh hưởng alert; output lưu đúng schema/version/input_hash; AI không được thay đổi `signals`/`notifications`/`paper_trades`.

**Fixture hồi quy (từ 5 cú đã soi):**
- Nạp dữ liệu nến 1m thật của COLLECT/ID/RECALL/HANA vào DB test (hoặc gọi REST khi test có mạng), chạy lại luồng trên cửa sổ thời gian đó; kiểm tra:
  - **Không hard-code giờ "đẩy" (09:30 / 16:45 / 17:30 / 22:00 / 17:30) là giờ signal.** Đó là lúc bắt đầu cú đẩy trong bảng 2.1; tín hiệu chỉ có thể xuất hiện **sau khi** nến đã đủ 5 phút tăng ≥4%, vol ≥10×, taker ≥65% — tức tại nến đóng trong/đầu cú đẩy, không phải trước đó. Khi dựng fixture, ghi lại `trigger_time` (close time) thực tế của từng cú và assert nó nằm sau giờ bắt đầu đẩy, với `leg_duration_min` tính từ nến nền (các cú mẫu ~23–77 phút ≤ 120; không assert cứng con số nếu bar thực tế khác).
  - Strategy A/B tạo trade và kết quả hợp lý (−5% TP hoặc SL/timeout); không trade nào giữ quá 120' kể từ `trigger_time`; B chỉ xác nhận trên nến sau trigger.
  - Outcome chỉ tính từ nến sau nến trigger tới `trigger_time+120'`; labels tương ứng (phần lớn XA/VUA_LEN_VUA_XA), mọi nhãn XA đều có dump xảy ra trong cửa sổ đó (không tính wick của nến trigger).
  - **Ca âm (long grind):** nạp HANA 19/12 (bơm từ 15:00 tới ~19:30 mới xả) → các nhịp sau 2h bị chặn bởi `leg_duration_min > 120`; nếu có signal đầu thì outcome 120' từ `trigger_time` không tính cú xả lúc 20:30 là `XA` (ngoài cửa sổ).
- Đây là **smoke test kỹ thuật**, không dùng để tuyên bố hiệu năng (số mẫu nhỏ, chọn lọc).

**Integration/Soak:**
- Mock WS server bơm message lỗi/thiếu field → parser không chết.
- Rút mạng 2 phút rồi khôi phục → WS/kline tự hồi, trade OPEN reconcile đúng theo replay nến; **không** retro-mở signal mới hay B-confirm bị lỡ (B đang ARMED → EXPIRED/MISSED_DATA nếu nến xác nhận bị lỡ quá `B_CONFIRM_MAX_LAG_SEC`).
- Kill app giữa phiên có signal/OPEN trade → khởi động lại không trùng alert/trade (dedupe_key + unique keys), nếu đang có `blocked_until` thì không gửi REST sớm.
- **Test rate-limit thực tế (v1.2):** chạy 48–72h; đếm 429/418 = 0; mock 418 có `retry-after` → mọi task/app + script đều dừng tới hết hạn (`api_state.blocked_until`), không gọi `/time`; mock 418 thiếu header → fallback 2→5→15→30; mock 429 → ghi block chung; sau ban 10 phút đầu ≤50% ngân sách; chạy script `tools/scan.py` song song → không vượt ad-hoc 300/phút và dừng khi production+reserve >770; process thứ hai thấy block trong DB.
- **Test enrichment (§16):** signal test → job external chạy nền, provider mock trả cơ cấu volume theo sàn + DEX pool → `/api/signals/{id}/context` trả đúng; provider lỗi/timeout → alert Binance vẫn gửi bình thường, context ghi `missing/stale`; không fetch external cho coin không có signal (kiểm tra request count).
- Chạy 48–72h với dữ liệu thật: theo dõi `docker stats` (RAM < 500MB–1GB), log lỗi, 429/418, latency từ `trigger_time` (close nến) → `detected_at` → `notifications.sent_at`.

**Tiêu chí nghiệm thu v1:**
1. Web dashboard cập nhật ≤ 2 giây cho giá/funding; danh sách universe đúng tiêu chí mcap (đối chiếu thủ công 10 coin, gồm 1 coin hệ số 1000 như 1000PEPE).
2. Mỗi signal hợp lệ → đúng 1 tin Telegram (mẫu đủ thông tin) trừ khi bị cap 20/giờ hoặc quá TTL (ghi rõ `alert_status`), không gửi cho coin ngoài universe/cooldown.
3. Tối thiểu 1 vòng chạy 72h: không crash, không 429/418, không mất nến đã đóng (so sánh số nến/symbol/ngày ≈ 1440 trừ lúc bảo trì).
4. Mọi con số PnL/outcome kiểm tra tay khớp ít nhất 3 trade mẫu (gồm 1 case qua funding và 1 case gap SL/TP); xác nhận slippage không bị trừ hai lần.
5. Một lệnh `docker compose up -d --build` từ máy sạch (có `.env`) dựng được toàn bộ hệ thống.
6. Không có trade OPEN/ARMED nào còn sống sau `trigger_time + 120'`; không có B entry hồi tố sau downtime; `outcome_status` không còn PENDING quá `trigger_time + 240'`.
7. **Rate-limit v1.2:** script ad-hoc/backfill bắt buộc dùng chung Gateway; thử gây 418 không làm task/script nào retry trong thời gian ban; `api_state.blocked_until` hiển thị đúng trên `/api/healthz`; sau ban chạy ≤50% trong 10 phút; không vượt phân bổ 700/100/300.
8. **Enrichment v1.2 (P6):** mỗi signal có (hoặc có trạng thái `missing/stale` rõ ràng cho) snapshot đa sàn; provider ngoài lỗi không làm mất/trễ alert; không có request external cho coin không có tín hiệu; AI tắt mặc định và không thể sửa alert/paper/outcome.

---

## 13. ĐÁNH GIÁ SAU 2–4 TUẦN CHẠY PAPER

### 13.1 Bảng điều khiển cần xem hằng tuần
- **Lưu lượng:** số signal/ngày, số alert/ngày, phân bố theo giờ VN (xem có bị dồn giờ nào không).
- **Chất lượng tín hiệu:** tỷ lệ `XA` / `BAY_TIEP` / `VUA_LEN_VUA_XA` / `DI_NGANG`; median `max_up_pct`; median `max_dd_from_peak_pct`; median `leg_duration_min`, `time_to_peak_min`, `dump_duration_min`. **Chỉ tính là XA khi cú xả nằm trong 120 phút kể từ tín hiệu** — bơm kéo dài nhiều giờ rồi mới xả không được tính.
- **Paper A vs B:** số lệnh, win rate, avg net %, expectancy/trade (sau phí+slippage), profit factor, tổng PnL USD trên $100/lệnh, lý do thoát, MFE/MAE trung bình, độ nhạy slippage 0.10/0.25/0.50%.
- **Phân nhóm (bucket):** theo market cap, score, vol_ratio_5m, taker_buy_5m, chg_5m, funding/basis lúc signal, giờ VN. Tìm nhóm nào dương ổn định và nhóm nào nên loại.
- **Near-miss / ngưỡng (v1.2):** số nến suýt đạt theo `failed_conditions` (ví dụ PRL `taker=0.64`), phân bố theo điều kiện thiếu; chỉ xem xét nới ngưỡng sau 3–4 tuần nếu dữ liệu cho thấy nhiều ca bị bỏ có outcome tốt; mọi thay đổi phải ghi log và chạy lại đủ mẫu.
- **Enrichment đa sàn (nếu P6 bật):** đối chiếu sau này giữa risk score (Binance share, top-1 venue, DEX liquidity, HHI…) và outcome/paper; **không** dùng để che kết quả hoặc đổi luật giữa kỳ — chỉ ghi nhận tương quan và xem xét ở kỳ đánh giá tiếp theo.
- **Đối chiếu thủ công:** ghi lại các lệnh bạn tự vào sau khi nhận alert (giá vào/ra, lý do) để so sánh với paper A/B — xem lợi thế của bạn nằm ở khâu chọn tín hiệu, chờ xả, hay thoát lệnh.

### 13.2 Tiêu chí quyết định (gợi ý, không cứng)
**Điều kiện đủ mẫu trước khi kết luận:** tối thiểu **3–4 tuần chạy** VÀ **≥100 trade A đã CLOSED** VÀ **≥30 trade B đã vào lệnh (CLOSED)**. Nếu sau 3–4 tuần chưa đủ mẫu → chỉ báo cáo sơ bộ, **kéo dài paper** thay vì vội kết luận "có/không edge" (nhất quán với nguyên tắc không đánh giá edge trên vài chục lệnh). Nếu tín hiệu quá ít, xem lại ngưỡng lọc/universe nhưng ghi rõ thay đổi và chạy thêm đủ mẫu mới.
- **Tín hiệu hữu ích về mặt quan sát:** tỷ lệ `XA` + `VUA_LEN_VUA_XA` ≥ 45% (trên các signal `DONE`, loại `INCOMPLETE`) và median `max_dd_from_peak_pct` ≤ −5% → alert đủ tốt để bạn canh tay.
- **Paper A/B có thể dùng làm quy tắc:** expectancy net > 0 (trên các trade CLOSED; B báo cáo thêm fill rate và expectancy theo signal) với slippage mặc định, profit factor ≥ 1.2, đồng thời dương ở ít nhất 2/3 giai đoạn và không phụ thuộc 1–2 lệnh lãi lớn.
- Nếu A âm nhưng B gần hòa/dương → giữ alert PUMP + DUMP_CONFIRM, bỏ ý định short theo A.
- Nếu cả hai âm rõ sau đủ mẫu → **không dùng để giao dịch thật**; giữ làm radar quan sát/nghiên cứu, chỉnh điều kiện (ví dụ thêm bộ lọc thanh khoản thấp, giờ phiên, taker-buy tại đỉnh, funding/basis) rồi forward-test lại từ đầu. Không "vặn tham số" liên tục cho đến khi đẹp trên chính dữ liệu vừa chạy (overfit).
- Trước khi cân nhắc tiền thật (nếu bao giờ): chỉ dùng phần vốn rất nhỏ, không đòn bẩy cao, luôn có stop; hiểu rủi ro trượt giá/thanh lý khi cú kéo tiếp diễn.

---

## 14. RỦI RO, GIỚI HẠN & VIỆC CẦN CHUẨN BỊ

### 14.1 Rủi ro kỹ thuật & cách giảm thiểu
| Rủi ro | Giảm thiểu |
|---|---|
| Rate limit 429/418 | Gateway dùng chung cho **mọi** request `fapi` (kể cả account/ad-hoc/notebook); tổng ≤ 1.100 weight/phút = production 700 + reserve 100 + ad-hoc 300; đọc header `X-MBX-USED-WEIGHT-1M`; 3 tầng poll có giới hạn slot WARM/HOT; **429/418 ghi `api_state.blocked_until` DB, dừng toàn bộ REST (kể cả `/time`) tới hết hạn, không retry ngay; 418 ưu tiên `retry-after`, thiếu header fallback 2→5→15→30 phút; sau ban 50%/10 phút**; ad-hoc chia batch ≤300/phút |
| WS rớt/rác dữ liệu | Heartbeat, reconnect backoff, parse chịu lỗi, `ws_age_s` trong health; REST fallback cho premiumIndex khi cần (qua Gateway) |
| Mất dữ liệu khi restart | `collector_state`, reconcile nến thiếu cho OPEN trade (replay), **không retro-entry B/signal mới** khi quá `SIG_MAX_LATENCY_SEC`/`B_CONFIRM_MAX_LAG_SEC`; idempotent unique keys; notification outbox có `dedupe_key`; `api_state` lưu `blocked_until`/`ramp_until` |
| BAPI Binance web đổi/thiếu/trùng symbol | Cache payload 1–3h trong DB, lọc `offline`/`fullyDelisted`, map hệ số hợp đồng tường minh (1000/1M; **không cắt số mù mò**), đối chiếu giá spot/futures, sửa tay `coin_mapping`, `manual_mcap_usd`, cờ `unknown_mcap`/`mcap_stale`; không coi BAPI là SLA chính thức |
| API ngoài (§16) đổi endpoint/giới hạn/quota/ToS | Adapter theo provider + cache + limiter riêng; lỗi 429/5xx/timeout → cache stale/`missing_data`, không chặn alert; ghi nguồn + thời điểm; không scrape website/không lách ToS; provider thay thế được (order config); map ticker trùng bằng contract/chain, ambiguous → không bịa |
| AI phân tích sai/ảo giác/prompt injection (§16) | Tắt mặc định; chỉ nhận snapshot có cấu trúc + delim rõ dữ liệu không tin cậy; output schema JSON, lưu model/prompt_version/input_hash; không cấp tool/không sửa alert/paper; timeout/fail-open; giới hạn số call/ngày |
| OpenCode Go hết quota/đổi key/model/đổi endpoint (§16.6) | Dùng `AI_BASE_URL=https://opencode.ai/inference/go`, `AI_MODEL=deepseek-v4.1-flash`, key `oc_sk_...` trong `.env` (không commit); có `AI_MAX_CALLS_PER_DAY=100`; 401/403 → log + tạm tắt AI, 429 đọc `retry-after`/cooldown, timeout/fail-open; lỗi AI không bao giờ chặn alert/paper; có thể đổi model/provider qua config khi Go đổi danh sách |
| Lộ API key read-only | Tắt mặc định; chỉ quyền đọc + IP whitelist VPS; `.env` quyền 600, không log key/signature, không lưu DB; allowlist GET tài khoản; có thể xoá/rotate key bất cứ lúc nào |
| Coin bị delist/đổi trạng thái | `exchangeInfo` refresh 12h, lọc `TRADING` + `underlyingType=COIN`; trade đang mở mà coin ngừng giao dịch → đóng trade với giá cuối + cảnh báo; trade B ARMED → CANCELLED |
| Funding khác 4h / đổi lịch | Dùng `T` từng symbol + `/fapi/v1/fundingInfo`; lưu `funding_events`; không giả định mọi coin 4h |
| Sai mcap do hệ số 1000/1M hoặc lệch mark/spot | Dùng giá spot/Alpha và `contract_multiplier`; đối chiếu tỷ lệ giá; test riêng 1000PEPE/1MBABYDOGE |
| Look-ahead do nến trigger / restart | Outcome chỉ dùng nến sau trigger; B không retro-entry; backfill không phát signal; gắn `INCOMPLETE` nếu thiếu dữ liệu |
| MySQL quá tải do ghi | Chỉ ghi nến 1m + sự kiện; upsert theo lô; retention 45–60 ngày; không ghi tick WS từng giây |
| Lệch giờ/trùng giờ | Mọi tính toán UTC ms; VN chỉ để hiển thị; NTP trên VPS |
| Web lộ ra ngoài | Basic auth + firewall/VPN/HTTPS; không publish MySQL; secrets trong `.env` file 600 |
| VPS không truy cập Binance được | Test trước bằng curl `/fapi/v1/time` và WS connect (chỉ lúc chưa có Gateway; sau đó qua Gateway) và chọn vùng VPS phù hợp; không dùng proxy lạ |
| Bị ban IP do quét tay (đã xảy ra 30/12) | Mọi script qua Gateway; không gọi `fapi` trực tiếp; đọc §4.8; khi bị 418 chờ hết `retry-after` (lần này 1182s ≈ 20 phút), không thử lại |

### 14.2 Rủi ro thị trường & giới hạn phân tích
- **Giả lập lạc quan:** paper không mô phỏng độ sâu sổ lệnh, trượt giá thật (spread/râu), bị thanh lý, funding biến động, hay việc không khớp được lệnh ngoài đời. Vì vậy luôn xem thêm bảng độ nhạy slippage 0.25–0.50%/chiều và coi kết quả paper là **cận trên**.
- **Cỡ mẫu:** 3–4 tuần có thể rơi vào một chế độ thị trường (altcoin sôi động hoặc trầm lắng). Kết quả quá khứ không đảm bảo tương lai.
- **Bỏ lỡ đợt bơm thứ hai cùng coin:** `base_low` neo vào đáy 240 nến nên nền mới ở mức cao hơn sau signal có thể không được nhận cho tới khi đáy cũ rời cửa sổ (xem 5.2). Đây là bảo thủ để chống báo lặp; nếu muốn bắt thêm, thiết kế bộ phát hiện "nền mới" riêng và forward-test lại, không hạ cooldown/ngưỡng chung.
- **Can thiệp thủ công:** nếu bạn tự vào lệnh thật bên cạnh, ghi chép để không đánh đồng với kết quả paper.
- **Ngưỡng taker 0.65 bỏ qua PRLUSDT 30/12/2026 (quyết định có chủ ý):** PRL có `taker_buy_5m = 0.64` (<0.65) nên không được alert; **không mở luồng riêng, không hạ ngưỡng ngay**. Chạy đủ mẫu, theo dõi `signal_near_misses`, chỉ nới dần nếu dữ liệu chứng minh có nhiều ca tương tự cho outcome tốt; thay đổi ngưỡng phải ghi log + chạy lại đủ mẫu.
- **Giới hạn của việc chỉ nhìn Binance:** Binance có thể chỉ chiếm một phần volume toàn cầu (ví dụ 20% ở Binance, 80% ở CEX/DEX khác). Vì vậy tín hiệu Binance thuần có thể đại diện cho một phần thanh khoản; §16 bổ sung cơ cấu volume đa sàn/DEX để **tham khảo rủi ro**, nhưng dữ liệu ngoài có thể thiếu/sai/trễ, không phải nguồn xác thực duy nhất và **không được dùng để thay đổi alert/paper/outcome**. Trong v1/P5, nếu P6 chưa bật, phải hiểu mọi kết luận rủi ro đa sàn là chưa đủ dữ liệu.
- **Không phải lời khuyên đầu tư.**

### 14.3 Chuẩn bị trước khi code
1. VPS + tên miền (tùy chọn) + xác nhận curl/WS tới Binance OK từ VPS.
2. Tạo bot Telegram (BotFather) → token + chat_id; nhắn thử 1 tin.
3. **Không cần CoinGecko hay API key cho dữ liệu lõi Binance.** *(Tùy chọn)* nếu muốn module My Account: tạo API key Binance **chỉ đọc**, tắt giao dịch/chuyển/rút tiền, whitelist IP VPS; để trống nếu chưa cần. *(Tùy chọn §16)* đăng ký key free tier cho provider external nếu cần quota cao hơn; mặc định CoinPaprika/DexScreener dùng được keyless theo chính sách hiện hành — kiểm tra lại ToS/endpoint tại thời điểm code. **AI:** dùng OpenCode Go hiện có — key `oc_sk_...` (Console API keys hoặc provider `opencode-go` trong `~/.local/share/opencode/auth.json`) điền `AI_API_KEY` trong `.env` (không commit); `ENABLE_AI_ANALYSIS=true` trong `.env` local; model mặc định `deepseek-v4.1-flash`.
4. Chọn mật khẩu MySQL, user/pass basic auth web.
5. Quyết định cấu hình ban đầu: giữ mặc định trong tài liệu hay đổi `SIG_CHG_5M_MIN_PCT`, `SIG_TAKER_BUY_5M_MIN`… (khuyến nghị giữ mặc định 2 tuần đầu).
6. Kênh ghi chép lệnh thật (nếu có) để đối chiếu sau: Google Sheet/Notion đơn giản (thời gian, coin, giá vào/ra, lý do).
7. Xác nhận thời gian chờ chạy paper tối thiểu 3–4 tuần trước khi kết luận — không đổi tham số liên tục trong lúc chạy.

---

## 15. PHỤ LỤC

### 15.1 Checklist vận hành hằng ngày (nhanh)
- [ ] Mở web: thanh trạng thái WS xanh, weight REST < 70%, **`blocked_until` trống**, có cập nhật giá.
- [ ] Xem tab Signals hôm qua: có signal nào nhãn gì, có cú nào giống 25–26/12 không; xem thêm near-miss nếu muốn cân nhắc ngưỡng (không đổi ngay).
- [ ] Xem Telegram: tin PUMP đến đúng giờ nào, có tin nào trùng/trễ bất thường không.
- [ ] Xem Paper: có trade nào OPEN kẹt quá 60' không; ARMED quá 90' chưa EXPIRED; có trade nào còn OPEN sau 120' kể từ tín hiệu không (phải không có).
- [ ] Hằng tuần: đọc bảng Stats, ghi chú bucket nào tệ; (tùy chọn) chạy backup restore thử.
- [ ] Nếu định quét thử/backfill: kiểm tra `api_state.blocked_until`, ước lượng weight, chia batch ≤300/phút, chỉ dùng `tools/scan.py`; gặp 418 → dừng, chờ đúng `retry-after`.
- [ ] Nếu P6 bật: xem tab “Phân tích đa sàn” trên signal; lỗi/stale của provider ngoài là bình thường, không ảnh hưởng alert.

### 15.2 Công thức nhanh (thẻ tổng hợp)
```
# --- nến tín hiệu t (open_time); trigger_time = open_time[t] + 60_000 (close time) ---
chg_5m        = close[t]/close[t-5] - 1
base_vol_1m   = median(qv[t-64..t-5])          # 60 nến, loại 5 nến gần nhất; cần >=30 nến; phải > 0
vol_ratio_5m  = sum(qv[t-4..t]) / (5 * base_vol_1m)
taker_buy_5m  = sum(tb[t-4..t]) / sum(qv[t-4..t])
score         = 40*clamp(chg_5m/0.10,0,1) + 30*clamp(log10(max(1,vol_ratio_5m))/2,0,1)
              + 30*clamp((taker_buy_5m-0.5)/0.3,0,1)

# --- short-burst filter: cửa sổ 240 nến GỒM nến tín hiệu ---
window           = các nến t-239 .. t
base_low         = min(low[i], i in window)
near_base_thresh = base_low * 1.02
leg_start_at     = open_time của nến MUỘN NHẤT trong window có low <= near_base_thresh
leg_duration_min = (trigger_time - leg_start_at)/60_000       # không có nhánh "không tìm thấy"
leg_gain_pct     = close[t]/base_low - 1
# điều kiện: 0.04 <= chg_5m; vol_ratio_5m >= 10; taker_buy_5m >= 0.65; qv_5m >= 30_000
#            leg_duration_min <= 120; leg_gain_pct >= 0.05;
#            leg_start_at >= last_signal_time (= trigger_time của signal trước)
#            trigger_time - last_signal_time >= 120 phút
#            base_vol_1m > 0; lag xử lý <= SIG_MAX_LATENCY_SEC

# --- outcome: CHỈ nến SAU nến tín hiệu: k = t+1 .. t+120 (close_time trong (trigger_time, trigger_time+120']) ---
peak_price        = max(high[k])
peak_at           = close_time của nến k đạt high cực đại SỚM NHẤT
trough_price      = min(low[k], k > peak_bar .. t+120)        # nếu peak ở t+120 -> NULL, max_dd = 0
max_up_pct        = (peak_price/trigger_price - 1)*100          # điểm %
max_dd_from_peak  = (trough_price/peak_price - 1)*100
trough_vs_trigger = (trough_price/trigger_price - 1)*100
ret_5m_pct        = (close[t+5]/trigger_price - 1)*100
did_dump = (max_dd_from_peak <= -5) and (trough_vs_trigger <= -2)
did_up   = (max_up_pct >= 5)

# --- paper short: slippage nằm trong giá hiệu dụng, KHÔNG trừ lần 2 ---
entry_price = entry_ref_price * (1 - slippage_rate)      # short bán thấp hơn
exit_price  = exit_ref_price  * (1 + slippage_rate)      # short mua lại cao hơn
qty         = notional / entry_price
pnl_gross%  = (entry_price - exit_price)/entry_price * 100
fees_usd    = notional * fee_rate * (1 + exit_price/entry_price)
fee_pct     = fees_usd / notional * 100
funding_usd = sum(qty * mark_at_settlement * funding_rate_at_settlement)
funding_pct = funding_usd / notional * 100               # có dấu: dương = short nhận
pnl_net%    = pnl_gross% - fee_pct + funding_pct
pnl_usd     = notional * pnl_net% / 100

# --- rate limit gateway (v1.2) ---
tong_ngan_sach = 1100 = production_scheduled 700 + reserve 100 + adhoc 300
weight_used_1m = max(weight_noi_bo, header_X-MBX-USED-WEIGHT-1M)
neu 429/418:
  wait_s = retry_after (429 fallback 60s; 418 thieu header: 2→5→15→30 phut)
  wait_eff_s = min(wait_s * 2^(ban_count-1), 60*60)   # tai pham trong 24h; 24h sach reset ban_count
  blocked_until = max(existing, now + wait_eff_s*1000 + (418 ? 60_000 : jitter_0_5s))
  ghi api_state; moi caller/process check truoc khi gui; KHONG goi fapi (ke ca /time) toi het han
  sau het ban: ramp_until = blocked_until + 10 phut, toc do <= 50% (550 weight/phut)
```

### 15.3 Mẫu tin Telegram ngắn (khi giới hạn/đơn giản)
```
🚨 PUMP #1042 COLLECTUSDT 0.03612 (+5.2% 5m) | KL 18.3× nền | Taker-buy 72% | Score 71 | MCap $45M
```

### 15.4 Bảng tra nhanh tham số nên thay đổi khi quá nhiều/ít alert
| Hiện tượng | Chỉnh tham số |
|---|---|
| Quá nhiều alert (>30/ngày) | Tăng `SIG_CHG_5M_MIN_PCT` lên 5–6%, hoặc `SIG_MIN_QV_5M_USD` lên 50–100k, hoặc đặt `SIG_MIN_SCORE_TO_ALERT` ≈ 55–60 |
| Quá ít alert (bỏ lỡ cú như HANA: vol 1.7× nền) | Với coin siêu mỏng, luật vol ≥10× sẽ không bắt HANA 26/12; muốn bắt loại này cần thêm luật phụ/riêng, không hạ vol chuẩn chung xuống thấp (dễ nhiễu) — cân nhắc "watch list mỏng" sau khi có dữ liệu |
| Alert đến chậm | Kiểm tra tầng HOT/WARM, độ lệch pha poll sau nến đóng, bật WS aggTrade cho HOT |
| 429/418 | Giảm `PROD_WEIGHT_BUDGET_PER_MIN`/`REST_WEIGHT_BUDGET_PER_MIN`, tăng `POLL_COLD_SEC`, giảm HOT symbols; dừng ad-hoc; kiểm tra `api_state.blocked_until`; **không retry ngay** |
| Muốn quét thử 48h nhiều mã | Không chạy burst; dùng `tools/scan.py` chia batch ≤300 weight/phút; pre-screen 5m trước, 1m chỉ cho shortlist ±3h |
| Bỏ lỡ cú như PRL (`taker=0.64`) | Không hạ ngưỡng ngay; theo dõi `signal_near_misses` 3–4 tuần, chỉ nới nếu dữ liệu chứng minh; ghi log thay đổi |
| Paper A thua nhiều, B đỡ hơn | Chuyển trọng tâm sang alert `DUMP_CONFIRM` + strategy B; vẫn giữ PUMP để quan sát |

### 15.5 Những việc KHÔNG làm (tránh sa đà)
- Không thêm DCA, nhồi lệnh, gồng lỗ, martingale, đòn bẩy cao.
- Không tự động đặt lệnh thật dù sau này thấy paper có lãi; paper chỉ là thước đo.
- Không đánh giá edge trên vài chục lệnh hoặc vài ngày.
- Không đổi tham số mỗi ngày để "chữa cháy" — ghi lại thay đổi, mỗi cấu hình chạy đủ mẫu.
- Không thêm tính năng phức tạp (ML cho tín hiệu, orderbook L2, đa sàn cho tín hiệu) trước khi v1 chạy ổn định và có dữ liệu paper đủ nhiều. Lớp enrichment đa sàn/AI (§16) chỉ làm sau tín hiệu, tắt được, không ảnh hưởng alert.
- Không gọi REST Binance trực tiếp ngoài Gateway; không retry 429/418 ngay; không lách ban bằng đổi proxy/endpoint.
- Không để dữ liệu/AI từ nguồn ngoài thay đổi điều kiện tín hiệu, alert, paper hoặc outcome; không scrape website vi phạm ToS.

---

## 16. PHÂN TÍCH ĐA SÀN & AI SAU TÍN HIỆU (v1.2 — enrichment, không ảnh hưởng alert)

### 16.1 Mục tiêu & quyết định
- **Alert vẫn 100% Binance:** điều kiện PUMP, universe, thời điểm gửi, nội dung alert, paper A/B và outcome **không đổi**. Telegram/alert không chờ dữ liệu ngoài.
- **Chỉ phân tích coin đạt điều kiện/có tín hiệu:** job enrichment chỉ chạy cho `signals` vừa tạo (hoặc coin/bar vừa đạt điều kiện signal); **không** quét toàn universe, không gọi API ngoài cho hàng trăm coin.
- **Mục đích:** bổ sung góc nhìn tổng quan để **tham khảo rủi ro** — coin đang được giao dịch ở đâu, volume chia sàn nào (Binance/CEX khác/DEX), thanh khoản DEX, mức độ tập trung, có dấu hiệu bất thường — rồi để **phân tích tất định + AI tùy chọn** tóm tắt.
- **Không dùng để:** phát sinh/loại bỏ signal, đổi alert, đổi paper, đổi outcome hay tự đặt lệnh. Nếu nguồn ngoài lỗi → alert Binance vẫn đi bình thường.
- **Bổ sung 30/12/2026 — AI Chat (§16.10):** ngoài brief phân tích tự động cho signal, P6 có thêm **AI Chat tổng quát** cho người dùng hỏi tự do bất kỳ điều gì (lịch sử pump/dump của coin, thời điểm nên/không nên vào lệnh, so sánh coin, dữ liệu ngoài…). AI Chat **không bị gán rule/schema/template nội dung**, chỉ có system prompt vai trò + dữ liệu/tool; được đọc mọi dữ liệu hệ thống (read-only) và tra cứu/cào dữ liệu công khai bên ngoài; **không ảnh hưởng** signal/alert/paper/outcome, không đặt lệnh, không ghi dữ liệu lõi và không lộ secret.

### 16.2 Luồng dữ liệu một chiều
```
Signal Binance (đã lưu + notification enqueue, cùng transaction)
        │
        ├─► (bắt buộc, nhanh) Telegram PUMP qua outbox — KHÔNG chờ external/AI
        │
        └─► signal_context (queue nền, sau signal)
                ├─ map base_asset → external_id (contract/chain ưu tiên)
                ├─ gọi provider external (limiter riêng, timeout, cache)
                ├─ chuẩn hóa → external_snapshot (summary/venues/dex_pools/risk_metrics)
                └─ (tùy chọn ENABLE_AI_ANALYSIS) analysis_worker → signal_analysis
                        └─► UI tab “Phân tích đa sàn” / GET /api/signals/{id}/context
                            (Telegram follow-up TG_NOTIFY_ANALYSIS=false mặc định)

(Người dùng chủ động hỏi — độc lập, không chờ signal)
User → UI /chat → ai_chat service (read-only)
        ├─ tool nội bộ: DB SELECT read-only mọi bảng nghiệp vụ + RAM live/health/metrics/logs + helper indicators/outcomes/paper/stats
        ├─ tool ngoài: web_search/web_fetch/scrape công khai + market APIs (CoinPaprika/DexScreener/CoinGecko/CMC…) + Binance klines lịch sử qua Gateway (ad-hoc, check api_state)
        ├─ OpenCode Go chat (streaming, multi-step tool loop, free-form — KHÔNG schema/rule nội dung)
        └─ lưu ai_chat_sessions/ai_chat_messages/ai_chat_tool_calls → stream SSE /api/chat + citation nguồn/thời điểm
   (nhánh phụ hoàn toàn read-only, không ghi signals/paper/outcomes/settings, không ảnh hưởng alert)
```
- Job `signal_context` idempotent theo `(signal_id, provider)`; chạy lại/làm mới qua API có giới hạn; cache theo `base_asset` (mặc định 30 phút) để nhiều signal cùng coin không gọi lặp.
- **Không bao giờ** đưa external vào trước bước tạo signal; tuyệt đối không dùng dữ liệu ngoài để tính `chg_5m/vol_ratio/taker/leg/score`.

### 16.3 Nguồn dữ liệu đề xuất (adapter, ưu tiên free/keyless trước)
> Lưu ý: API/plan/giới hạn của các nhà cung cấp thay đổi theo thời gian; tại thời điểm code phải kiểm tra lại docs/ToS. Không scrape website; chỉ dùng API công khai/ có key hợp lệ.

| Provider | Dữ liệu chính | Endpoint/ghi chú | Vai trò |
|---|---|---|---|
| **CoinPaprika** (mặc định) | Mọi thị trường của coin: sàn, cặp, giá, volume 24h, **share volume** theo sàn; có cả CEX/DEX tùy coverage | `GET https://api.coinpaprika.com/v1/coins/{coin_id}/markets?quotes=USD` (và `/v1/coins` để map id/symbol). Free tier ~20.000 calls/tháng, keyless theo chính sách hiện hành; giới hạn chung ~10 req/s/IP — vẫn tự bóp xuống `EXTERNAL_MAX_REQUESTS_PER_MIN=30` | Nguồn chính cho **cơ cấu volume theo sàn** |
| **DexScreener** (mặc định) | Pair DEX theo token address/chain: dex, pair, liquidity USD, volume 1h/6h/24h, price, fdv/marketCap | `GET https://api.dexscreener.com/...` (search/token-pairs; ~300 req/phút, keyless theo docs 2026). Kết hợp `contract_address`/`chain_id` từ Alpha/spot để tránh nhầm token trùng ticker | Nguồn chính cho **DEX liquidity / pool** |
| **CoinGecko** (tùy chọn) | `/coins/{id}` có `tickers` top 100 (và `/coins/{id}/tickers` nếu có gói phù hợp) kèm volume theo sàn, trust score | Lưu ý 2026: một số endpoint tickers yêu cầu gói **Analyst** trở lên; endpoint `/coins/{id}` free/Demo có giới hạn ticker — kiểm tra lại tại thời điểm code. Không bật mặc định nếu chỉ dùng free tier | Đối chiếu chéo/cross-check nếu có key/gói |
| **CoinMarketCap** (tùy chọn) | Market pairs/volume theo sàn, quotes; website có trang Markets nhưng **không scrape** | API Basic free ~15.000 credits/tháng, 50 req/phút; một số endpoint market-pairs cần gói cao hơn — kiểm tra. Có thể dùng key nếu muốn | Đối chiếu chéo/nguồn thay thế |
| **CryptoCompare / CoinDesk Data (CCData)** (tùy chọn) | Volume theo sàn, OHLCV, exchange data | Free tier có giới hạn credit (~100k/tháng theo khảo sát 2026); endpoint/plan có thể đổi | Dự phòng khi cần độ phủ CEX cao |
| **CoinLore / LiveCoinWatch** (dự phòng) | Giá, vốn hóa, volume, danh sách sàn (free/keyless hoặc free key) | Chất lượng/độ phủ thấp hơn; chỉ dùng fallback nếu provider chính thiếu | Fallback rẻ, không SLA |
| **Kaiko / CCData Enterprise / CoinAPI** (trả phí, tùy chọn) | Dữ liệu đa sàn chuẩn hóa, lịch sử, SLA | Chỉ cân nhắc khi cần độ tin cậy cao/backtest; chi phí lớn, ngoài phạm vi v1 | Nâng cấp tương lai |

**Nguyên tắc chọn:** ít nhất 2 nguồn độc lập cho cơ cấu volume (CoinPaprika + DEX từ DexScreener; tùy chọn CoinGecko/CMC để đối chiếu). Nếu chỉ một nguồn trả lời → ghi `confidence` thấp/`missing_data`; không coi là sự thật tuyệt đối. Không bao giờ gọi provider từ browser.

### 16.4 Mapping token (tránh nhầm coin trùng ticker)
- Tận dụng `coin_mapping.contract_address`/`chain_id` (Alpha/spot) + `normalized_base`; ưu tiên match theo **contract/chain** trước, sau đó mới tới symbol + tên + `listingCex`/`marketCap`.
- Kết quả lưu `external_asset_map.match_status`: `matched` (confidence cao), `ambiguous` (nhiều ứng viên/không chắc), `unmatched`. **`ambiguous`/`unmatched` → không lấy số, hiển thị “chưa đủ dữ liệu đa sàn”**, không đoán bừa.
- Với coin Alpha/futures-only: dùng chain/contractAddress trong Alpha list; nếu thiếu → unmatched; có thể bổ sung map tay qua `/settings`/bảng `coin_mapping` sau này.

### 16.5 Chuẩn hóa dữ liệu & chỉ số rủi ro tất định
Mỗi snapshot lưu `summary` + `venues` + `dex_pools` + `risk_metrics` + `missing_data`; tất cả kèm `provider`, `fetched_at`, `stale` (nếu quá `EXTERNAL_CACHE_MIN * 2` hoặc từ cache cũ khi provider lỗi).

**`venues[]` chuẩn hóa:** `{venue, venue_type: cex|dex, pair, volume_24h_usd, volume_share_pct, price_usd?, trust_score?, source}`; gộp theo sàn (nhiều pair cùng sàn cộng volume) và tách DEX pool.

**`risk_metrics` (tất định, tính từ external + Binance đã có):**
- `total_volume_24h_usd` (tổng các sàn nguồn external), `binance_volume_24h_usd`, `binance_share_pct = binance / total × 100`; `cex_share_pct`, `dex_share_pct`.
- `venues_count`, `top1_venue_share_pct`, `top3_venue_share_pct`, `hhi = Σ(share_i²)` (0–1, càng cao càng tập trung 1 sàn).
- `dex_liquidity_usd` (tổng liquidity các pool khớp token), `dex_volume_24h_usd`, `dex_pool_count`, pool age nếu có.
- `turnover_ratio = total_volume_24h / market_cap` (dùng mcap Binance đã có), `binance_qv24 / total_volume_24h`.
- `price_divergence_pct`: lệch giá Binance mark vs giá trung bình/median external (nếu có) — cảnh báo perp lệch giá thị trường.
- `data_quality`: `sources_ok`, `sources_failed`, `stale`, `match_status`, `missing_fields`.
- **Cách diễn giải (không tuyệt đối):** Binance share thấp + DEX liquidity mỏng + HHI cao → rủi ro thao túng/trượt giá cao hơn; Binance share thấp nhưng nhiều CEX/DEX thanh khoản sâu → giá có thể được thị trường toàn cầu dẫn dắt, cần xem thêm basis/funding/OI. Không có công thức nào biến thành “chắc chắn xả”.

**Risk tier tất định (để AI diễn giải, có thể chỉnh sau khi có dữ liệu):** ví dụ `UNKNOWN` nếu thiếu dữ liệu; `HIGH` nếu một trong: Binance share thấp + `dex_liquidity_usd` < ngưỡng, HHI > ngưỡng, venues_count ≤ 2, missing_data nhiều; `MEDIUM`/`LOW` theo bảng ngưỡng cấu hình được (không chặn alert). Lưu raw metrics để tính lại sau.

### 16.6 AI analysis (tùy chọn — dùng **OpenCode Go**; tắt mặc định trong code, `.env` người dùng có thể bật)
- **Provider/cấu hình (chốt 30/12/2026):** dùng **OpenCode Go** hiện có của chủ dự án, không dùng API LLM khác.
  - `AI_PROVIDER=opencode-go`; `AI_BASE_URL=https://opencode.ai/inference/go`; `AI_MODEL=deepseek-v4.1-flash` (mặc định; có thể đổi sang model khác trong danh sách Go như `deepseek-v4-pro`, `kimi-k3`, `glm-5.3`, `minimax-m3.1-flash`… — kiểm tra `GET {AI_BASE_URL}/v1/models` hoặc Console Go; model phải hỗ trợ Chat Completions, đa số text model đều được Console chuyển tiếp).
  - **Endpoint gọi:** `POST {AI_BASE_URL}/openai/v1/chat/completions` (OpenAI Chat Completions tương thích; `stream=false`).
  - **Header bắt buộc/khuyến nghị theo tài liệu OpenCode Go:** `Authorization: Bearer ${AI_API_KEY}`; `x-opencode-session: ses_pumpshort_<signal_id>` (stable session id cho mỗi conversation/signal để Go routing + prompt cache; Go yêu cầu session header); `User-Agent: pump-short-radar/1.0` (tự nhận diện client, không dùng user-agent mặc định của thư viện HTTP); `Content-Type: application/json`.
  - **Key:** personal/service key OpenCode Go (`oc_sk_...`) trong Console → API keys, hoặc key provider `opencode-go` đang có trong `~/.local/share/opencode/auth.json` của máy chạy OpenCode. `.env` local đã điền `AI_API_KEY` từ key `opencode-go` hiện có (không in/log key, không commit `.env`); `.env.example` để trống placeholder; `ENABLE_AI_ANALYSIS=true` trong `.env` local, mặc định code/example là `false` để an toàn khi chưa có key.
  - **Không dùng free-tier models** của OpenCode từ app ngoài (tài liệu OpenCode: free-tier chỉ dùng trong OpenCode, client ngoài nhận 403); chỉ dùng model Go/paid bằng key Go.
- **Chỉ chạy sau tín hiệu**, dùng input đã chuẩn hóa (không gửi dữ liệu thô khổng lồ): `signal metrics Binance` (giá, chg, vol, taker, leg, funding, basis, mcap, score) + `external_snapshot.risk_metrics/summary` + `missing_data`. **Phân biệt:** mục 16.6 này là brief rủi ro có JSON schema cố định cho tab signal; **AI Chat tự do §16.10 là kênh hỏi đáp riêng, không áp schema/risk_level/rule nội dung**.
- **Request/response:** body `{model: AI_MODEL, messages: [{role:system, content: prompt v+version}, {role:user, content: JSON snapshot}], stream:false, max_tokens: đủ lớn (mặc định 600)}`; parse `choices[0].message.content` rồi validate **JSON schema bắt buộc**: `{risk_level: LOW|MEDIUM|HIGH|UNKNOWN, risk_score: 0..100, summary_vi: string, reasons: [{metric, value, interpretation}], missing_data: [...], confidence: 0..1}`; lưu `signal_analysis` kèm `provider/model/prompt_version/input_hash/latency/status/cost` (nếu response có `usage.cost/opencode`). Model DeepSeek có thể trả thêm `reasoning_content` — **chỉ lấy `content`**; nếu `max_tokens` quá nhỏ, reasoning có thể “ăn” hết budget làm `content` rỗng → đặt `max_tokens` đủ lớn (≥600) và coi content rỗng/parse fail là `FAILED`, giữ risk score tất định.
- **Kiểm tra kết nối key (30/12/2026):** `GET {AI_BASE_URL}/v1/usage` → 200 (`rolling`/`weekly`/`monthly`), `GET {AI_BASE_URL}/v1/models` → 200 (42 model, có `deepseek-v4.1-flash`), `POST /openai/v1/chat/completions` → 200 trả `{"ok": true}` với `usage.cost=0` trong hạn Go. Khi code P6 nên có health-check nhẹ (usage/models) để báo key hết hạn/401 rõ ràng, không gọi chat liên tục.
- **Không dùng AI để:** phát hiện signal, sửa alert, tạo/bỏ paper, đổi outcome, đặt lệnh. Nếu bật `TG_NOTIFY_ANALYSIS`, chỉ gửi **tin follow-up** sau alert PUMP, gắn nhãn “phân tích tham khảo”, không thay thế tin PUMP.
- **Guardrail:** timeout `AI_TIMEOUT_SEC=20`; lỗi/timeout → `FAILED`, alert/paper không ảnh hưởng; giới hạn `AI_MAX_CALLS_PER_DAY=100` (đếm theo ngày UTC, lưu DB/log); không gửi API key/vị thế/tài khoản; prompt tách rõ dữ liệu không tin cậy (tên token, text nguồn) để giảm prompt injection; không cấp tool; log redact; model/prompt version hóa; `input_hash` để tái lập; chi phí/usage theo dõi.
- **Quota/lỗi OpenCode Go:** theo dõi usage qua `GET {AI_BASE_URL}/v1/usage` (header Bearer) cho `rolling` (5h), `weekly`, `monthly` — có thể hiển thị ở `/settings`/health nhưng lỗi usage không ảnh hưởng alert; `401/403` (key sai/hết hạn/không có Go/không có quyền) → log + tạm tắt AI tới khi sửa key; `402` (hết balance nếu bật Use balance) → bỏ qua; `429` (đạt rate/allowance) → đọc `retry-after` nếu có, backoff/cooldown, không retry dồn; `5xx/timeout` → `FAILED`. Go dành cho traffic kiểu coding-agent, có giám sát abuse: giữ payload ngắn gọn, không spam, tôn trọng quota/ToS. Dữ liệu: DeepSeek V4.1 Flash 1214 trên Go được ghi ZDR 0 ngày theo tài liệu (thỏa thuận gia hạn theo tháng — kiểm tra lại khi code); vẫn chỉ gửi metrics tối thiểu, không gửi secret/vị thế.
- **Tất định trước, AI sau:** luôn lưu risk score tất định (rule-based) để so sánh với AI; nếu AI mâu thuẫn thì giữ cả hai + cờ; không để AI ghi đè risk metrics.
- **Đánh giá sau:** đối chiếu `risk_level`/`risk_score` với outcome/paper sau 3–4 tuần; chưa dùng để kết luận edge hay chặn alert cho tới khi dữ liệu đủ mẫu và cập nhật kế hoạch.

### 16.7 Hiển thị & API
- Trang `/signals/{id}` (hoặc modal từ `/signals`, `/`): tab **“Phân tích đa sàn”** gồm:
  - Bảng **cơ cấu volume theo sàn**: sàn, loại (CEX/DEX), cặp, volume 24h, % share; dòng Binance nổi bật; cảnh báo nếu Binance share < ngưỡng.
  - Thẻ **DEX**: số pool, liquidity USD, volume 24h, sàn DEX, pool chính.
  - Thẻ **Risk**: risk tier/score tất định, HHI, top-1 venue, turnover, price divergence; badge `stale/missing/ambiguous`.
  - **AI brief** (nếu bật): risk_level, tóm tắt tiếng Việt, lý do, missing data, model/prompt_version/thời gian; nút “Làm mới” (rate-limited).
- API: `GET /api/signals/{id}/context` (trả snapshot external + analysis), `POST /api/signals/{id}/context/refresh` (chỉ signal; giới hạn 1 lần/5 phút/signal; không gọi nếu đang `blocked`/provider đang backoff).
- Telegram: alert PUMP giữ nguyên mẫu Binance (có thể thêm link web tới tab phân tích); follow-up phân tích **mặc định tắt** (`TG_NOTIFY_ANALYSIS=false`), nếu bật thì gửi sau, không chặn/không thay tin PUMP, tôn trọng `expires_at` riêng.

### 16.8 Lỗi, cache, rate limit & ToS
- Adapter có limiter riêng theo provider (`EXTERNAL_MAX_REQUESTS_PER_MIN=30`, không tính vào 1.100 weight `fapi`), timeout 10s, retry tối đa 1–2 lần có backoff; 429 đọc `retry-after` của provider; không dùng IP/proxy lách.
- Cache `external_snapshot` theo `base_asset` 30 phút; khi provider lỗi dùng cache còn hạn (đánh dấu `stale`), hết hạn → `missing_data`, **không chặn** alert/paper.
- Adapter enrichment tự động ưu tiên API và **không scrape website**; tuân thủ ToS/attribution của từng provider (CoinGecko/CMC có thể yêu cầu ghi nguồn/gói trả phí); API key để `.env` quyền 600, không log/gửi browser; provider có thể đổi endpoint — adapter cho phép thay/thêm provider mà không sửa luồng signal. **Ngoại lệ riêng cho AI Chat (§16.10):** tool `web_fetch`/research của chat được phép fetch/cào trang công khai theo yêu cầu người dùng, có timeout/cache/citation, không dùng cho enrichment tự động và không ảnh hưởng lõi.
- Không gọi external cho coin không có signal (kiểm tra metric `external_requests_total` chỉ tăng khi có signal/refresh).

### 16.9 Giới hạn cần biết
- Dữ liệu external có thể thiếu coverage (nhất là token Alpha/futures-only nhỏ), trễ, hoặc khác thời điểm với nến Binance; vì vậy chỉ là **góc nhìn tham khảo**, không phải sự thật tuyệt đối. Luôn hiển thị `source/fetched_at/stale/missing`.
- Coin trùng ticker rất phổ biến; nếu không match được contract/chain → `ambiguous/unmatched`, không hiển thị số đoán mò.
- AI có thể sai/ảo giác; chỉ đọc kết quả như một ý kiến có dẫn chứng, đối chiếu risk metrics và tự quyết định. Không dùng AI để che điều kiện tín hiệu hay thay đổi lịch sử.
- **ToS Binance:** dữ liệu công khai tần suất thấp cần tuân thủ điều khoản; không đăng nhập, không dùng dữ liệu người khác. ToS provider ngoài cũng phải tuân thủ.


### 16.10 AI Chat tổng quát — trợ lý hỏi đáp tự do, không gán rule nội dung (P6-11 → P6-16, bổ sung 30/12/2026)

**Mục tiêu:** người dùng có thể hỏi AI bất kỳ câu hỏi nào về dữ liệu hệ thống hoặc thị trường: “coin này đã có những lần pump/dump nào?”, “lịch sử INITUSDT 7 ngày qua ra sao?”, “lúc này nên vào lệnh hay không nên vào?”, “so sánh A/B tuần này”, “xu hướng / tin tức / dữ liệu ngoài về coin X”… AI cần hiểu ngữ cảnh sâu, tự gọi dữ liệu cần thiết và trả lời theo yêu cầu người dùng.

**Nguyên tắc thiết kế (bắt buộc):**
- **Không gán rule cho AI Chat:** không output schema cố định, không ép `risk_level/risk_score`, không template câu trả lời, không danh sách rule cứng/whitelist chủ đề, không bắt AI phải kết luận theo công thức có sẵn. AI được tự do lập luận và trả lời như một chat assistant thực thụ.
- **Chỉ gán vai trò + dữ liệu:** system prompt chỉ mô tả AI là ai (trợ lý phân tích dữ liệu của Pump-Short Radar, có quyền đọc toàn bộ dữ liệu hệ thống và tra cứu ngoài), hướng dẫn phong cách: trả lời đúng trọng tâm, súc tích/ít lan man, nêu nguồn + thời điểm dữ liệu, phân biệt số liệu thật với suy luận, nói rõ khi thiếu dữ liệu/không chắc chắn. Prompt lưu file/DB có version, người dùng có thể sửa vai trò; không nhồi rule nghiệp vụ vào prompt.
- **Dữ liệu đa dạng:** AI nhận/tool đọc được đúng dữ liệu cần cho từng câu hỏi thay vì nhồi toàn bộ DB vào context một lần; có thể đọc lịch sử nhiều phiên, tự gọi nhiều tool liên tiếp rồi tổng hợp.
- **Không làm thay đổi lõi:** AI Chat là kênh read-only độc lập; không tạo/sửa/xóa signal, trade, outcome, notification, settings; không đặt lệnh thật; không ảnh hưởng alert/paper/outcome Binance.

**Quyền truy cập của AI Chat:**
- **Tool nội bộ (read-only):**
  - SQL SELECT trên mọi bảng nghiệp vụ: `symbols`, `coin_mapping`, `token_info_cache`, `klines_1m`, `signals`, `signal_near_misses`, `paper_trades`, `paper_skips`, `funding_quotes`, `notifications`, `app_settings`, `job_runs`, `api_state`, `my_trades`/account data (nếu module My Account bật), `external_asset_map`/`external_snapshot`/`signal_analysis` (khi P6 enrichment có).
  - Chỉ SELECT/SHOW/EXPLAIN, timeout + row limit, tham số hóa, **chặn DML/DDL và cấm xem/tải bí mật** (API key, secret, token Telegram, mật khẩu DB, web password, raw Authorization/signature).
  - API/RAM hiện có: `/api/live`, `/api/signals*`, `/api/paper*`, `/api/stats*`, `/api/healthz`, `/metrics`, poller/limiter snapshots, log ứng dụng đã redact; helper phân tích dùng lại `indicators/outcomes/paper/stats` (không side effect).
  - Dữ liệu tài khoản (`my_trades`, số dư/vị thế) chỉ đọc khi `ENABLE_PRIVATE_ACCOUNT=true`; không gửi API key/secret ra ngoài; có thể tóm tắt/che bớt dữ liệu nhạy cảm.
- **Tool ngoài (do người dùng hỏi, không chờ signal):**
  - `web_search` + `web_fetch`/scrape trang công khai (HTML/text/PDF, có cache, timeout, giới hạn kích thước, ghi URL + fetched_at làm citation; không đăng nhập/không vượt paywall/không lấy dữ liệu người khác; tôn trọng pháp luật/ToS vận hành).
  - Dữ liệu thị trường ngoài: CoinPaprika, DexScreener, CoinGecko/CMC/CryptoCompare/LiveCoinWatch… như §16.3 hoặc provider khác cấu hình được; không bị giới hạn “chỉ coin có signal” cho câu hỏi của người dùng.
  - Dữ liệu Binance: đọc DB nội bộ trước; nếu cần nến lịch sử ngoài retention hoặc symbol chưa được lưu, gọi Binance public qua **Gateway/RateLimiter hiện có** ở bucket ad-hoc (≤300 weight/phút, check `api_state.blocked_until`, không lách ban); không gọi fapi trực tiếp ngoài Gateway.
  - Mọi kết quả tool trả kèm `source`, `fetched_at`, `stale/cached`, `missing_data`; lỗi/timeout/429 của tool không chặn AI trả lời bằng dữ liệu sẵn có, AI phải nói rõ phần nào không lấy được.

**Kiến trúc & dữ liệu chat:**
- Service `app/services/ai_chat.py`: session manager, tool registry/executor (read-only), prompt builder (system prompt version + lịch sử + rolling summary + tool results), OpenCode Go client streaming, cost/usage accounting.
- Bảng (migration `sql/008_ai_chat.sql`): `ai_chat_sessions`, `ai_chat_messages`, `ai_chat_tool_calls` như P6-13; lịch sử chat không nằm trong dữ liệu lõi và có thể xóa theo phiên.
- Provider: **OpenCode Go** `POST {AI_BASE_URL}/openai/v1/chat/completions`; `AI_CHAT_MODEL` (mặc định `AI_MODEL`/`deepseek-v4.1-flash`, đổi được sang model mạnh hơn trong Go); header `Authorization: Bearer ${AI_API_KEY}`, `x-opencode-session: ses_pumpshort_chat_<session_id>`, `User-Agent: pump-short-radar/1.0`; `stream` SSE về UI; tool-calling loop nhiều bước tới `AI_CHAT_MAX_TOOL_STEPS`; loại bỏ `reasoning_content`, chỉ dùng `content`/tool_calls; lưu usage/cost.
- API: `GET/POST /api/chat/sessions`, `PATCH/DELETE /api/chat/sessions/{id}`, `POST /api/chat/sessions/{id}/messages` (trả stream SSE hoặc JSON), `GET /api/chat/sessions/{id}/messages`, `POST /api/chat/{id}/cancel`; tất cả sau Basic Auth + CSRF header cho request ghi; browser không gọi OpenCode Go/provider trực tiếp.
- UI `/chat`: sidebar lịch sử phiên + tạo/đổi tên/xóa; khung chat streaming; hiển thị tool đang chạy (“đang đọc signals…”, “đang tìm web…”); citation bấm được (link DB/API/URL + thời điểm); copy/export Markdown; gợi ý câu hỏi nhanh; responsive PC/mobile; nút dừng câu trả lời.
- Cấu hình: `ENABLE_AI_CHAT` (mặc định false trong code/example, local bật được), `AI_CHAT_MODEL`, `AI_CHAT_MAX_TOKENS=4096`, `AI_CHAT_MAX_TOOL_STEPS=12`, `AI_CHAT_WEB_ENABLED=true`, `AI_CHAT_MAX_CALLS_PER_DAY=300`, `AI_CHAT_SYSTEM_PROMPT_FILE`/prompt version; các giới hạn này là **kỹ thuật/vận hành** (chi phí, timeout, an toàn hạ tầng), không phải rule nội dung câu trả lời.

**Bảo mật & vận hành (không phải rule nội dung):**
- Read-only tuyệt đối với lõi; tool executor allowlist read-only, không shell/filesystem host, không truy cập `.env`/secret, không gọi endpoint giao dịch/account mutation; kết quả tool được coi là dữ liệu không tin cậy để tránh prompt injection từ web/tên token.
- Không log/gửi ra provider: API key, secret, raw signature, token Telegram; chỉ gửi dữ liệu cần thiết cho câu hỏi/ngữ cảnh; account data chỉ include khi người dùng hỏi và module bật.
- Timeout/stream cancel; tool lỗi/timeout/429 → fail-open cho câu trả lời; AI provider 401/402/403/429/5xx → báo lỗi rõ cho người dùng, không chết task/không ảnh hưởng alert; giới hạn call/token/ngày và usage/cost log/metric `ai_chat_calls_total`, `ai_chat_tokens_total`, `ai_chat_cost_usd`, `ai_chat_tool_errors_total`.
- Không dùng AI Chat để che/sửa lịch sử signal/trade/outcome; câu trả lời là phân tích tham khảo, có thể sai; ưu tiên nêu rõ nguồn/thời điểm dữ liệu và phần thiếu.
- Test (`test_ai_chat.py`): system prompt chỉ mô tả vai trò; tool read-only chặn ghi/xóa/DDL/secret; mock DB/web/market/klines + SSE + multi-step + lỗi; lưu session/message/tool_call; cap token/call; không đổi lõi/alert; zero secret leak.
