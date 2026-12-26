# task.md — Kế hoạch thực thi theo phase

**Dự án:** Pump-Short Radar — Binance USDⓈ-M Perpetual (paper only)  
**Phiên bản tài liệu:** 1.0 (khớp kế hoạch v1.1 sau review)  
**Ngày tạo:** 26/12/2026  
**Nguồn chuẩn:** `docs/ke-hoach-pump-short-radar.md` (v1.1), lý do sửa ở `docs/review-ke-hoach-pump-short-radar.md`, quy tắc code ở `agents.md`.

> **Cách dùng file này:** làm tuần tự P0 → P5, không nhảy phase khi gate trước chưa đạt. Mỗi task đánh `[x]` chỉ khi code xong + test/check tương ứng đạt + ghi chú kết quả thực tế. Nếu phát hiện kế hoạch cần sửa: ghi vào mục **Ghi chú** của task, cập nhật tài liệu trước, không tự đổi triết lý lõi.

---

## 0. Bất biến & quy ước chung

### 0.1 Triết lý lõi (không thay đổi)
- **100% dữ liệu Binance:** Futures public REST/WS + Binance spot asset products + Alpha token list (BAPI công khai). Không CoinGecko/CMC/nguồn ngoài.
- **Chỉ báo & paper:** không đặt lệnh thật; key Binance chỉ tùy chọn read-only, tắt mặc định.
- **Tín hiệu trên nến 1m đã đóng:** `trigger_time` = close time của nến kích hoạt.
- **Chỉ bắt cú bơm ngắn:** `leg_duration_min ≤ 120` tại tín hiệu; "30'–2h" là khung quan sát, không phải cận dưới leg.
- **Outcome cứng 120 phút** từ `trigger_time`, chỉ nến **sau** nến tín hiệu; không gia hạn.
- **Paper A/B song song**, không DCA, không nhồi lệnh, không gồng lỗ, không martingale, không auto-trade.
- **Không làm v1:** backtest engine, ML, orderbook L2, tín hiệu thanh lý/on-chain, đa sàn, đặt lệnh thật.

### 0.2 Quy ước thời gian & đơn vị (bắt buộc)
- DB lưu timestamp **epoch ms UTC (BIGINT)**; hiển thị giờ VN (UTC+7) ở formatter/UI/Telegram.
- Mốc là **close time** của nến: `trigger_time`, `detected_at`, `opened_at`, `confirmed_at`, `closed_at`, `peak_at`, `trough_at`, `expires_at`, `armed_until`.
- Mốc là **open_time**: `leg_start_at`, `last_processed_bar`, `klines_1m.open_time`, `collector_state.last_closed_open_time`.
- Nến tín hiệu `t`: `trigger_time = open_time[t] + 60_000`; nến sau tín hiệu `t+1..t+120`.
- Cửa sổ leg: `240` nến đã đóng gồm nến tín hiệu `[t−239..t]`.
- Đơn vị: tính toán dùng tỷ lệ thập phân (`0.04`, `0.65`, `-0.002`); config theo % người đọc (`SIG_CHG_5M_MIN_PCT=4.0`); DB cột `_pct` lưu **điểm phần trăm** (`4.25` = +4.25%, kể cả `leg_gain_pct`, `pnl_pct_*`); `taker_buy_*`, `vol_ratio_*`, `funding_rate` là tỷ lệ thập phân. Chuyển đổi một lần ở boundary.

### 0.3 Trạng thái phase
| Phase | Nội dung | Ước tính | Trạng thái | Gate hoàn thành |
|---|---|---|---:|---|
| P0 | Khung dự án, Docker, DB, auth, health | 0.5 ngày | Chưa bắt đầu | `docker compose up` xanh, `/api/healthz` OK |
| P1 | Universe, market cap, WS, rate limiter, kline poller | 1.5 ngày | Chưa bắt đầu | 24h chạy ổn, không 429/418, dữ liệu 1m đều |
| P2 | Indicators, signal engine, Telegram, Dashboard realtime | 1.5 ngày | Chưa bắt đầu | Signal đúng luật + Telegram + fixture smoke |
| P3 | Outcome, Paper A/B, Stats, Settings, Account tùy chọn | 1.5–2 ngày | Chưa bắt đầu | PnL/outcome khớp tay, restart an toàn, stats đủ KPI |
| P4 | Hardening, test tải, soak 48–72h, backup/restore | 1 ngày | Chưa bắt đầu | Nghiệm thu v1 đạt toàn bộ mục 12.3 |
| P5 | Chạy paper 3–4 tuần, đánh giá | 3–4 tuần | Chưa bắt đầu | Đủ mẫu tối thiểu + báo cáo quyết định |

> **Khung dự án đã tạo sẵn:** các file `.py`, `.html`, `.js`, `.css`, `.sql`, test, `ops/*` hiện là file rỗng để điền dần theo task. Các file cấu hình gốc (`.gitignore`, `.dockerignore`, `.env.example`, `.env`, `requirements*.txt`, `Dockerfile`, `docker-compose.yml`, `pytest.ini`, `README.md`, `agents.md`, `docs/task.md`) đã có nội dung.

---

## P0 — Khung hạ tầng, cấu hình & nền tảng

### Mục tiêu
Dựng bộ khung chạy được bằng 1 lệnh: app FastAPI + MySQL, cấu hình đầy đủ, healthcheck, basic auth, kết nối DB, schema SQL nền, cấu trúc thư mục đúng kế hoạch.

### Giải thích
P0 chưa có logic thị trường. Mục tiêu là tạo “xương sống” để các phase sau không phải sửa hạ tầng. Cần khóa sớm các quyết định: 1 process/1 worker, MySQL UTC + BIGINT ms, config env + DB override, `/api/healthz` miễn auth, secrets không commit.

### Yêu cầu cụ thể
- [ ] **P0-01 — Kiểm tra khung thư mục:** đối chiếu cây file với `docs/ke-hoach-pump-short-radar.md` §11.2; không thiếu file, không thừa module ngoài kế hoạch.
- [ ] **P0-02 — Config loader:** `app/config.py` dùng `pydantic-settings`, đọc toàn bộ biến trong `.env.example`; validate kiểu/khoảng; nạp override từ `app_settings` sau khi DB sẵn sàng; hot-reload `app_settings` mỗi 10s; `OUTCOME_HORIZON_MIN=120` là hằng số cố định không cho sửa nóng. Log cấu hình đã che secret.
- [ ] **P0-03 — Database layer:** `app/db.py` tạo async engine + session; `DATABASE_URL` từ env; pool cấu hình hợp lý; kiểm tra kết nối lúc startup có retry/backoff; `app/models.py` khớp DDL.
- [ ] **P0-04 — Schema SQL:** điền `sql/001_schema.sql` đúng §9.1 + bảng phụ §9.2:
  - `symbols` (gồm `mcap_price_source`, `mcap_stale`, `hysteresis_count`, `in_universe`, `universe_reason`), `klines_1m`, `signals` (gồm `trigger_time` close time, `alert_status`, `pump_duration_min`, `outcome_status` có `INCOMPLETE`), `paper_trades` (gồm `entry_ref_price`/`exit_ref_price`, `funding_events`, `expires_at`), `notifications` (gồm `dedupe_key` UNIQUE, `expires_at`, `next_attempt_at`, status `EXPIRED`), `app_settings`, `collector_state` (`last_closed_open_time`), `coin_mapping` (`contract_multiplier`), `token_info_cache` (payload), `job_runs` (PK job), `my_trades` tùy chọn.
  - Charset `utf8mb4`, collation `utf8mb4_0900_ai_ci`, InnoDB, index/unique đầy đủ.
- [ ] **P0-05 — FastAPI skeleton:** `app/main.py` lifespan start/stop background tasks (P0 chỉ placeholder), mount static/templates, include router; `/api/healthz` không auth trả JSON trạng thái `{status, db, ws_age_s, poller, notify_pending, jobs}`; `/metrics` text debug; basic auth middleware cho toàn bộ route khác.
- [ ] **P0-06 — Auth & security:** HTTP Basic dùng `WEB_USERNAME`/`WEB_PASSWORD` (hoặc tên env đã thống nhất trong `.env.example`); so sánh constant-time; healthz exempt; không log credentials; `WEB_PASSWORD` mặc định phải đổi.
- [ ] **P0-07 — Docker:** `Dockerfile` (python:3.12-slim, non-root nếu được, healthcheck), `docker-compose.yml` (mysql:8.4 healthcheck, volume, schema mount, app depends_on healthy, port 8080, logging rotation, không map 3306). `docker compose config` sạch.
- [ ] **P0-08 — .env & README:** `.env.example` đủ mọi biến; `.env` local có giá trị placeholder/đủ để chạy compose nhưng **không chứa secret thật**; `.gitignore` bỏ `.env`; `.dockerignore` bỏ `.git`, `.env`, venv, cache, docs, backups; `README.md` quick start + cảnh báo bảo mật.
- [ ] **P0-09 — Logging cơ bản:** JSON log ra stdout có `ts`, `level`, `logger`, `job`, `msg`, `context`; không log token/key/password; log lỗi startup rõ ràng.

### Checklist test
- [ ] `docker compose config` không lỗi, không có secret hard-code trong compose.
- [ ] `docker compose up -d --build` → MySQL healthy, app healthy, `curl http://127.0.0.1:8080/api/healthz` trả 200 không cần auth.
- [ ] Route `/` hoặc `/api/symbols` khi chưa auth → 401; sai mật khẩu → 401; đúng mật khẩu → không 401.
- [ ] Restart app/MySQL: volume còn dữ liệu, schema không bị init lại lỗi, health xanh lại.
- [ ] `docker compose exec mysql mysql ... SHOW TABLES` thấy đủ bảng trong `sql/001_schema.sql`; `SHOW VARIABLES LIKE 'time_zone'` là UTC.
- [ ] `python -m compileall app` xanh; unit test config validate range (ví dụ nạp `REST_MAX_CONCURRENCY=0` bị từ chối).
- [ ] Kiểm tra `.env` không bị git track (nếu đã init git: `git status --ignored` thấy `.env` ignored).
- [ ] Log startup không chứa password/token/API key.

### Kết quả bàn giao
- Docker chạy được 2 container; `/api/healthz` xanh; DB có schema đầy đủ; config loader hoàn chỉnh; auth hoạt động; tài liệu `.env.example`/`README.md` đầy đủ.

### Ghi chú
- Chưa viết bất kỳ lời gọi Binance nào ở P0; healthz chỉ kiểm tra nội bộ.
- Nếu dùng `pydantic-settings` + `app_settings`, cần tránh circular import: `config` không import `db` ở top-level; loader DB override tách hàm riêng.
- `sql/001_schema.sql` hiện đang rỗng; điền theo §9 kế hoạch, sau đó giữ migration `sql/00x_*.sql` cho thay đổi sau này.

---

## P1 — Dữ liệu: universe, market cap, WS, rate limit, poller nến 1m

### Mục tiêu
Lọc đúng universe CORE 1M–500M (và pool UNKNOWN_WATCH tùy chọn), lưu market cap đúng đơn vị/hệ số, chạy WS mark price + REST poll nến 1m 3 tầng trong ngân sách rate limit, không 429/418, restart tự hồi.

### Giải thích
Đây là nền dữ liệu cho mọi phase sau. Sai market cap (đặc biệt hợp đồng 1000/1M) hoặc sai tầng poll sẽ làm signal/outcome/paper sai dây chuyền. P1 kết thúc bằng chạy thật tối thiểu 24h để có dữ liệu nến 1m ổn định và bằng chứng rate limit an toàn.

### Yêu cầu cụ thể

#### P1-A. Rate limiter & Binance REST client
- [ ] **P1-A1 — `binance/ratelimit.py`:** token bucket weight/phút + semaphore concurrency ≤ `REST_MAX_CONCURRENCY` (mặc định 8); giữ `REST_RESERVE_WEIGHT_PER_MIN` (100) cho retry/backfill/account; API acquire(weight, priority, symbol); ưu tiên `ARMED/OPEN > HOT > WARM > COLD > backfill`; theo dõi weight đã dùng theo cửa sổ 60s; khi chạm 70–80% kích hoạt chế độ giảm tải cho scheduler; hỗ trợ pause toàn cục khi 418.
- [ ] **P1-A2 — `binance/rest.py`:** một client `httpx.AsyncClient` duy nhất cho `fapi`; mọi request đi qua limiter; đọc header `X-MBX-USED-WEIGHT-1M` sau mỗi request để đối chiếu; retry 5xx/timeout tối đa 3 lần (0.5s, 1.5s, 4s + jitter); 429 đọc `Retry-After` + jitter, tạm dừng request không khẩn cấp; 418 ưu tiên `Retry-After`, nếu không có thì backoff 2→5→15→30 phút, không thử lại sớm; WS không bị ảnh hưởng; log JSON.
- [ ] **P1-A3 — BAPI scheduler riêng:** limiter riêng cho Alpha/asset products (không tính weight fapi), timeout 20s, 1–3 giờ/lần, backoff, không ảnh hưởng alert.

#### P1-B. Universe & market cap
- [ ] **P1-B1 — `exchangeInfo`:** refresh lúc start + 12h; lọc `contractType=PERPETUAL`, `quoteAsset=USDT`, `marginAsset=USDT`, `status=TRADING`, `underlyingType=COIN`; lưu `symbols` precision/onboard/status; loại INDEX (BTCDOM, ALL).
- [ ] **P1-B2 — Ticker 24h:** task `universe_refresh` mỗi 60s gọi `GET /fapi/v1/ticker/24hr` (1 request, weight ~40), cập nhật `qv24_usd`, `last_price`, `price_change_24h_pct`; KHÔNG gọi ticker lẻ từng symbol.
- [ ] **P1-B3 — `token_info.py`:** fetch Alpha list + spot asset products; cache **payload/snapshot** vào `token_info_cache` + supply/nguồn vào `symbols`/`coin_mapping`; lọc Alpha `offline`/`fullyDelisted`; xử lý trùng symbol khác chain (ưu tiên `listingCex=true`/khớp tên, còn lại chờ map tay); lấy `cs` + giá spot `c` cho USDT spot TRADING; chỉ dùng giá spot/Alpha trước, fallback `mark / contract_multiplier`.
- [ ] **P1-B4 — Hệ số hợp đồng:** `coin_mapping.contract_multiplier`: `1000*` → 1000; `1M*`/`1000000*` → 1_000_000; `1INCH`, `0G`, `2Z`, `4` → 1; đối chiếu tỷ lệ `mark_futures / giá_spot` (hoặc Alpha) ≈ hệ số; lệch → không tự map, ghi log/map tay. Test 1000PEPE, 1MBABYDOGE, 1000000MOG, 1INCH, 0G, 2Z, 4.
- [ ] **P1-B5 — Công thức mcap:** `price_per_token = spot_c → alpha_price → mark_futures / multiplier`; `market_cap_usd = manual_mcap_usd ?? circulating_supply × price_per_token`; lưu `mcap_source` (`binance_alpha|binance_spot|manual|oi_proxy|unknown`) và `mcap_price_source` (`spot|alpha|mark_fallback|manual`); mcap lỗi/timeout → giữ cache cũ, đánh dấu `mcap_stale`.
- [ ] **P1-B6 — Hysteresis & 2 pool:** `CORE`: mcap known + 1M–500M + qv24≥`MIN_QV24_USD` (nếu bật); coin mới phải đạt ngưỡng chuẩn; coin đã ở CORE chỉ rời khi 2 vòng `universe_refresh` (60s) liên tiếp mcap <0.8M hoặc >600M hoặc qv24<0.8×min; lưu `hysteresis_count`. `UNKNOWN_WATCH` chỉ khi `USE_OI_PROXY_FOR_UNKNOWN=true` + OI notional trong `OI_PROXY_MIN_USD..MAX` + qv24; `market_cap_usd=NULL`; alert chỉ khi `ALERT_UNKNOWN_MCAP=true`.
- [ ] **P1-B7 — Vào/ra universe:** coin vào pool poll → backfill 240 nến đã đóng + `collector_state`; coin rời CORE → ngừng signal mới nhưng vẫn poll nếu còn trade ARMED/OPEN hoặc outcome PENDING; delist thật → theo 4.5/14.1.

#### P1-C. WebSocket mark price & funding
- [ ] **P1-C1 — `binance/ws.py`:** kết nối `wss://fstream.binance.com/ws/!markPrice@arr@1s`; parse array `s,p,i,r,T`; lưu RAM `live[symbol] = {mark, index, funding, nextFunding, ts}`; không ghi DB từng giây; reconnect backoff 1→2→4→…30s + jitter; làm mới sau 23h; heartbeat stale >60s reconnect + `/api/healthz` đỏ; parser bỏ qua message lỗi/thiếu field/symbol lạ, không chết task.
- [ ] **P1-C2 — Funding metadata:** gọi `/fapi/v1/fundingInfo` khi start + 12h; map `fundingIntervalHours` theo symbol; fallback dùng `T`/mặc định 8h; lưu RAM phục vụ paper về sau.
- [ ] **P1-C3 — `ws_hot` tùy chọn:** nếu bật, subscribe/unsubscribe `@aggTrade` hoặc `<symbol>@kline_1m` cho tối đa 20 symbol HOT (không bắt buộc v1); nếu làm phải tôn trọng 10 msg/s, 1024 stream/connection; unsubscribe khi hết HOT và không còn ARMED/OPEN.

#### P1-D. Kline poller 3 tầng
- [ ] **P1-D1 — `poller.py`:** mỗi symbol thuộc đúng 1 tier; COLD 60s lệch pha :02–:25 chia đều theo symbol; WARM 15s (`abs(chg_15m)≥1.5%` hoặc `vol_15m≥3× nền` hoặc score gần ngưỡng); HOT 5s (signal trong 30', trade ARMED/OPEN, hoặc `abs(chg_5m)≥3%`/`vol_5m≥6× nền`); `HOT_TTL_MIN=30` không áp dụng cho ARMED/OPEN; single-flight per symbol.
- [ ] **P1-D2 — Budget scheduler:** ước tính weight động theo tier; giới hạn slot WARM/HOT theo budget còn lại; reserve ≥100; chạm 80% → ngừng nhận WARM mới, giãn WARM 30–60s, dừng backfill; không hạ ARMED/OPEN; COLD có thể giãn 90–120s + `limit=5` (weight 1) và bù đủ nến.
- [ ] **P1-D3 — Poll & lưu nến:** poll `klines?interval=1m&limit=3` (weight 1); nến cuối đang chạy chỉ dùng hiển thị, không vào signal/outcome/paper; nến đã đóng upsert `klines_1m` batch; bỏ qua nến đã có; theo dõi `collector_state.last_closed_open_time`.
- [ ] **P1-D4 — Backfill:** khi coin mới vào hoặc reconcile, gọi `limit=241` (weight 2) rồi bỏ nến đang chạy để có đúng 240 nến đã đóng; hàng đợi riêng, ưu tiên HOT, throttle 1–2 req/s nền; **backfill không bao giờ phát signal/alert/paper**.
- [ ] **P1-D5 — Late/restart rules:** reconcile nến thiếu cho symbol HOT/ARMED/OPEN/outcome PENDING; lưu `last_processed_bar` cho trade; nến đã đóng quá `SIG_MAX_LATENCY_SEC` không tạo signal mới; B ARMED quá `B_CONFIRM_MAX_LAG_SEC` → `EXPIRED/MISSED_DATA` (sẽ hoàn thiện ở P3).

### Checklist test
- [ ] Unit `test_ratelimit.py`: bucket không vượt 1100/phút; reserve 100 không bị poll thường ăn; 429 đọc Retry-After; 418 không thử lại trước backoff; ưu tiên ARMED/OPEN > HOT > WARM > COLD; concurrency ≤8.
- [ ] Unit `test_universe.py`: lọc đúng 517→515 COIN (loại BTCDOM/ALL) theo snapshot; `1000PEPE` mcap dùng spot hoặc mark/1000, không sai 1000×; `1INCH/0G/2Z/4` multiplier 1; hysteresis cần đúng 2 vòng liên tiếp; coin mới ngoài 1M–500M bị loại; unknown không vào CORE; OI proxy vào UNKNOWN_WATCH và không được coi là mcap.
- [ ] Unit `test_token_info.py`: parse Alpha (COLLECT/RECALL/HANA), spot `cs` (ID); bỏ offline/fullyDelisted; trùng chain chọn listingCex/khớp tên; lỗi BAPI dùng cache cũ; payload cache restart không cần fetch lại.
- [ ] Mock WS test: message thiếu field/lỗi/symbol lạ không làm chết parser; reconnect sau stale; RAM cập nhật mark/funding/T.
- [ ] Mock REST test: poll trả 3 nến → chỉ xử lý nến đã đóng; nến đang chạy không vào signal; backfill 241 bỏ đúng nến cuối; upsert không tạo trùng.
- [ ] Integration nhẹ: chạy 2–3 giờ với Binance thật (hoặc mock dài) → không 429/418; header weight thực tế ≤ ngân sách; HOT/WARM/COLD đổi tầng đúng; coin ARMED/OPEN không bị rớt tầng.
- [ ] **Gate 24h thật:** ghi log 24h: universe CORE ~đúng số lượng kỳ vọng; ≥250–300 coin có nến 1m đều (nếu universe đủ lớn); đếm nến/symbol/ngày ≈1440 trừ bảo trì; không 429/418; WS reconnect tự động; `/api/symbols`/`/api/live` trả mcap/qv24/last đúng; đối chiếu tay 10 coin (có 1 coin hệ số 1000).
- [ ] Restart app giữa chừng: không mất dữ liệu nến đã đóng, backfill bù đúng, không tạo signal từ backfill.

### Kết quả bàn giao
- Universe CORE/UNKNOWN_WATCH hoạt động, mcap lưu đúng nguồn/hệ số; WS mark price + fundingInfo chạy; poller 3 tầng có budget scheduler; dữ liệu `klines_1m` 24h liên tục; API `/api/symbols`, `/api/live` (snapshot cơ bản) trả dữ liệu thật.

### Ghi chú
- Không được dùng mark futures thô làm giá token cho hợp đồng 1000/1M.
- `universe_refresh` 60s dùng ticker weight ~40; đừng gọi ticker lẻ.
- BAPI không SLA: luôn cache payload + cờ stale/unknown; không chặn pipeline nếu BAPI lỗi.
- Nếu 24h đầu chưa đủ 250–300 coin do thị trường/bộ lọc qv24, ghi nhận số thực tế và kiểm tra lại ngưỡng theo config, không tự hạ chuẩn để đủ số.

---

## P2 — Indicators, Signal Engine, Telegram, Dashboard realtime

### Mục tiêu
Tính đúng chỉ báo trên nến đã đóng, phát tín hiệu PUMP đúng luật (leg ≤120', cooldown, không lặp cùng leg), gửi Telegram đúng 1 tin/signal (có dedupe/TTL/cap), web realtime + trang Signals hiển thị đúng.

### Giải thích
P2 là trái tim radar. Mọi phép tính phải tất định, có unit test số tay. Không dùng nến đang chạy, không backfill signal. Telegram phải chống trùng/trễ/cap; web chỉ là lớp hiển thị dữ liệu backend, không gọi Binance trực tiếp.

### Yêu cầu cụ thể

#### P2-A. Indicators (`app/services/indicators.py` — hàm thuần)
- [ ] **P2-A1 — Input/output rõ ràng:** nhận list nến đã đóng (theo `open_time` tăng dần), trả dataclass/dict: `chg_1m/5m/15m/1h`, `qv_5m`, `base_qv_1m`, `vol_ratio_5m`, `taker_buy_1m/3m/5m`, `high_5m`, `base_low`, `leg_start_at`, `leg_duration_min`, `leg_gain_pct`, `score`. Không đọc DB/network, không `now()`.
- [ ] **P2-A2 — Công thức & guard:**
  - `base_qv_1m = median(qv[t−64..t−5])`, 60 nến loại 5 nến gần nhất; cần ≥30 nến hợp lệ (qv=0 vẫn hợp lệ); nếu `base_qv_1m=0` hoặc `qv_5m=0` → không đủ điều kiện, không chia 0.
  - `vol_ratio_5m = qv_5m/(5×base_qv_1m)`; `taker_buy_5m = Σtb/qv_5m`; `taker_buy_3m`/1m tương tự, mẫu số 0 → None/không đạt.
  - Leg: cửa sổ 240 nến `[t−239..t]`; `base_low=min(low)`; `leg_start_at=open_time` nến muộn nhất có `low ≤ base_low×1.02`; không có nhánh fallback bịa `t−240m`; nếu chưa đủ 240 nến thì dùng số nến hiện có nhưng phải ≥65 nến baseline; `leg_duration_min=(trigger_time−leg_start_at)/60_000` với `trigger_time=open_time[t]+60_000`; `leg_gain_pct=(close[t]/base_low−1)`.
  - `score` clamp 0..100: `40*clamp(chg_5m/0.10,0,1) + 30*clamp(log10(max(1,vol_ratio_5m))/2,0,1) + 30*clamp((taker_buy_5m−0.50)/0.30,0,1)`.
- [ ] **P2-A3 — Units:** trả tỷ lệ thập phân cho tầng tính; formatter/DB tự đổi sang điểm %; không trộn đơn vị.

#### P2-B. Signal engine (`app/services/signals.py`)
- [ ] **P2-B1 — Điều kiện luật PUMP:** đánh giá trên nến đã đóng `t`, đủ đồng thời: `chg_5m ≥ 0.04`; `vol_ratio_5m ≥ 10`; `taker_buy_5m ≥ 0.65`; `qv_5m ≥ 30_000`; `base_qv_1m>0`; `leg_duration_min ≤ 120`; `leg_gain_pct ≥ 0.05` (0 = tắt); symbol thuộc universe hợp lệ (CORE, hoặc UNKNOWN_WATCH nếu bật proxy + `ALERT_UNKNOWN_MCAP`).
- [ ] **P2-B2 — Chống lặp & cooldown:** `last_signal_time` = `trigger_time` của signal gần nhất đã lưu cho symbol (bất kể `alert_status`); điều kiện `leg_start_at >= last_signal_time`; `trigger_time − last_signal_time >= 120 phút`; unique `(symbol, trigger_time)`; không bao giờ dùng `now` cho cooldown.
- [ ] **P2-B3 — Latency & backfill:** chỉ tạo signal khi `now − trigger_time ≤ SIG_MAX_LATENCY_SEC` (120s); nến backfill hoặc nến lỡ quá ngưỡng không tạo signal, ghi log `missed_bars`.
- [ ] **P2-B4 — Flags & score:** lưu flags `funding_neg` (funding ≤ −0.2% hoặc basis ≤ −3%), `extended` (chg_15m ≥ +15% hoặc chg_24h ≥ +40%), `mcap_unknown`; lưu snapshot mcap/qv24/funding/basis/chg/vol/taker/leg/score vào `signals` đúng cột/đơn vị.
- [ ] **P2-B5 — Alert cap & status:** đếm signal `QUEUED/SENT` trong 60' theo `trigger_time`; dưới `SIG_MAX_ALERTS_PER_HOUR=20` → tạo notification `PUMP:{signal_id}` + `alert_status=QUEUED` cùng transaction; vượt cap → vẫn lưu signal, tạo paper/outcome sau này, đặt `alert_status=SUPPRESSED_CAP`, không tạo notification PUMP; áp dụng `SIG_MIN_SCORE_TO_ALERT` nếu >0.
- [ ] **P2-B6 — Flags cảnh báo chỉ thông tin:** không chặn alert vì funding âm/basis âm/mcap unknown (trừ điều kiện universe); UI/Telegram hiển thị dòng cảnh báo.

#### P2-C. Telegram outbox (`app/services/telegram.py` + `notifications`)
- [ ] **P2-C1 — Outbox worker:** poll `notifications` PENDING còn hạn (`expires_at IS NULL OR now <= expires_at`), `next_attempt_at` đến hạn; gửi tuần tự ≤1 msg/s/chat; thành công → `SENT` + `sent_at`; lỗi 429 đọc `retry_after`; retry tối đa 3 lần với backoff, lưu `attempts`, `error`, `next_attempt_at`; hết lượt → `FAILED`; quá `expires_at` → `EXPIRED`, không gửi; cập nhật `signals.alert_status=SENT`/`FAILED` khi phù hợp.
- [ ] **P2-C2 — Dedupe:** unique `dedupe_key`; `PUMP:{signal_id}`, `DUMP_CONFIRM:{signal_id}`; enqueue cùng transaction với signal/trade; restart không gửi trùng; nếu gửi xong crash trước update chấp nhận tối đa 1 tin trùng (ghi chú).
- [ ] **P2-C3 — Format tin PUMP:** HTML parse mode; escape symbol/nội dung; đủ: symbol, giá, 5m/15m/1h, KL 5m + vol_ratio, taker-buy 5m, score, mcap, qv24, funding, basis, cảnh báo, link web (dùng `PUBLIC_BASE_URL`) và Binance; ≤4096 ký tự; test không gửi tin rỗng.
- [ ] **P2-C4 — Các loại khác (khung sẵn):** `DUMP_CONFIRM` (sẽ nối ở P3), `PAPER`, `OUTCOME`, `DAILY` (07:05 VN), `TEST`; toggle `TG_NOTIFY_*`; `/api/telegram/test` gửi tin test.
- [ ] **P2-C5 — Backlog priority:** nếu nhiều tin chờ, chọn tin còn hạn theo score giảm dần (chỉ trong backlog, không hồi tố signal tương lai).

#### P2-D. Web realtime & API nền
- [ ] **P2-D1 — `/api/live`:** snapshot universe từ RAM/DB: `{symbol, price, chg1m, chg5m, chg15m, chg1h, qv5m, volRatio5m, takerBuy5m, score, state, mcap, funding, basis, legDurationMin, legGainPct}`; block state gồm `COLD/WARM/HOT`, `PUMP vừa báo`, `DÀI (>120') — không alert`, `ARMED`, `OPEN (A/B)`, cảnh báo discount/funding âm.
- [ ] **P2-D2 — WS nội bộ `/ws/live` (hoặc SSE `/api/stream`):** gom dữ liệu mỗi 1s; event `signal` đẩy ngay khi có signal; client chậm → gửi snapshot mới nhất (drop frame cũ); browser không gọi Binance.
- [ ] **P2-D3 — Dashboard `/`:** bảng sort/filter đủ cột theo §8.1; modal biểu đồ nến 1m/5m (Lightweight Charts vendor thật, không để file rỗng khi chạy) + marker signal + paper trade + link Binance; thanh trạng thái (giờ VN, số coin, WS, weight REST, signal hôm nay, tin chờ gửi).
- [ ] **P2-D4 — Trang `/signals` + `/api/signals`, `/api/signals/{id}`:** danh sách/filter theo ngày/nhãn/symbol, phân trang; chi tiết signal + outcome + paper sẵn khung (P3 nối dữ liệu).
- [ ] **P2-D5 — `/api/klines`:** trả nến 1m/5m (5m tổng hợp từ 1m), phân trang `before/limit`; chỉ dữ liệu DB (không gọi Binance từ browser).

### Checklist test
- [ ] `test_indicators.py`: số tay cho chg/median/vol_ratio/taker/score; clamp score 0–100; `base_qv_1m=0`/`qv_5m=0` không chia 0 và không đủ điều kiện; median loại đúng 5 nến gần nhất.
- [ ] `test_leg.py`: cửa sổ 240 gồm nến t; duration tính từ trigger close = +1 phút cho nến t; coin sideway 12h rồi +6%/5m → leg ngắn pass; coin grind +1%/10m suốt 4h + nến +4%/5m → `leg_duration_min>120` bị loại; leg 23' pass (không có cận dưới 30'); broadcast 4h có nghỉ 2h → chỉ báo lại khi cooldown + leg mới thỏa; `leg_start_at == last_signal_time` được phép, `<` bị chặn.
- [ ] `test_signals.py`: đủ/thiếu từng điều kiện; leg >120 không signal; cooldown tính giữa `trigger_time` (không phụ thuộc `now`); unique `(symbol, trigger_time)`; cap 20/giờ theo thứ tự thời gian chỉ chặn alert, vẫn lưu signal; `alert_status` đúng; nến lỡ > `SIG_MAX_LATENCY_SEC` không tạo signal; backfill không tạo signal.
- [ ] `test_telegram_format.py`: escape HTML, ≤4096 ký tự, đủ trường, không tin rỗng; status transitions; `dedupe_key` unique; tin quá `expires_at` → `EXPIRED`; retry 429 đọc `retry_after`; cap không hồi tố.
- [ ] Integration: signal test → tạo đúng 1 row `signals` + 1 row `notifications`; kill/restart worker không gửi trùng; `/api/live` và `/ws/live` cập nhật; dashboard mở được trên điện thoại (responsive).
- [ ] **Fixture smoke 5 cú** (COLLECT/ID/RECALL/HANA): nạp nến 1m thật vào DB test; **không hard-code giờ đẩy 09:30/16:45/17:30/22:00 là giờ signal**; xác nhận `trigger_time` (close time) nằm sau giờ bắt đầu đẩy và trong cửa sổ luật; leg các cú ~23–77' ≤120; **ca âm HANA 19/12** (bơm 15:00→19:30) các nhịp sau 2h bị chặn `DÀI`; không có nhãn XA cho xả 20:30 ngoài cửa sổ (phần outcome test ở P3).
- [ ] Kiểm tra web không gọi trực tiếp `fapi.binance.com`/`fstream` (devtools/network hoặc grep code).

### Kết quả bàn giao
- Indicators + signal engine + flags/score hoàn chỉnh; Telegram outbox gửi đúng, dedupe/TTL/cap; `/api/live`, `/ws/live`, Dashboard, Signals page chạy với dữ liệu thật/mock; fixture smoke P2 đạt.

### Ghi chú
- Không đổi ngưỡng signal trong lúc test fixture để “cho ra signal đẹp”; fixture chỉ để xác nhận luật.
- Nến đang chạy có thể hiển thị ở UI nhưng tuyệt đối không tính chỉ báo tín hiệu.
- Nếu thêm nguồn BAPI/WS khác, cập nhật kế hoạch trước.

---

## P3 — Outcome, Paper A/B, Stats, Settings, My Account (tùy chọn)

### Mục tiêu
Đo outcome đúng 120' từ tín hiệu (không look-ahead), mô phỏng paper A/B trung thực sau phí/slippage/funding, thống kê đủ KPI/định nghĩa mẫu số, cấu hình hot-reload, trang Settings/Stats/Paper hoạt động; module My Account tùy chọn tách biệt, an toàn.

### Giải thích
P3 quyết định chất lượng bằng chứng của toàn hệ thống. Mọi quy tắc thời gian/giá/funding phải khớp kế hoạch §6–§9. Không được “làm đẹp” kết quả bằng cách bỏ EXPIRED khỏi báo cáo, tính look-ahead, trừ trùng slippage hoặc dùng nến tín hiệu làm outcome.

### Yêu cầu cụ thể

#### P3-A. Outcome (`app/services/outcomes.py`)
- [ ] **P3-A1 — Cửa sổ:** chỉ các nến `t+1..t+120` (close_time trong `(trigger_time, trigger_time+120']`); không bao giờ dùng high/low nến tín hiệu; `trigger_price=close[t]`.
- [ ] **P3-A2 — Peak/trough:** `peak_price=max(high[t+1..t+120])`; `peak_at=close_time` nến đạt max sớm nhất; `trough_price=min(low[peak_bar+1..t+120])`, `trough_at` nến đạt min sớm nhất; **không lấy low cùng nến đỉnh**; peak ở nến cuối `t+120` → `trough=NULL`, `max_dd=0`, `dump_duration=NULL`.
- [ ] **P3-A3 — Metrics:** `max_up_pct`, `max_dd_from_peak_pct`, `trough_vs_trigger_pct`, `time_to_peak_min`, `time_to_trough_min`, `pump_duration_min`, `dump_duration_min`, `ret_5m/15m/30m/60m/120m` = điểm phần trăm; returns `(close[t+k]/trigger−1)*100`; funding/basis at peak nếu có snapshot.
- [ ] **P3-A4 — Label:** `did_dump = max_dd_pct ≤ −5 AND trough_vs_trigger_pct ≤ −2`; `did_up = max_up_pct ≥ +5`; map `XA/BAY_TIEP/VUA_LEN_VUA_XA/DI_NGANG`; chỉ gắn nhãn khi `DONE`.
- [ ] **P3-A5 — Finalize:** chốt `DONE` khi đủ 120 nến sau trigger + buffer 2'; nếu sau 240' từ `trigger_time` vẫn thiếu nến → `INCOMPLETE`, label NULL, không kéo horizon; lưu `outcome_evaluated_at`. Nến mới của symbol cập nhật dần theo thứ tự; restart tiếp tục đúng trạng thái.
- [ ] **P3-A6 — Recompute labels (tùy chọn):** endpoint/nút chỉ tính lại label theo ngưỡng hiện tại trên các signal `DONE` (dùng metrics thô đã lưu), không phải backtest trade; không đổi outcome đã `INCOMPLETE`.

#### P3-B. Paper engine (`app/services/paper.py`)
- [ ] **P3-B1 — Khởi tạo A:** mỗi signal tạo trade A (nếu cap max open cho phép; mặc định `PAPER_MAX_OPEN_PER_STRATEGY=0` → luôn tạo): `entry_ref=trigger_price`, `entry_price=entry_ref*(1−slip)`, `opened_at=trigger_time`, stop=`high_5m×1.01`, TP=`entry_price×0.95`, `expires_at=min(opened_at+60', trigger_time+120')`.
- [ ] **P3-B2 — Khởi tạo B ARMED:** mỗi signal tạo B `ARMED`, `armed_until=trigger_time+90'`, `peak_ref_price=high[t]` (high nến tín hiệu, đã biết tại close); chỉ xét nến `k≥t+1`; cập nhật `peak_ref=max(peak_ref, high[k])` mỗi nến đóng; xác nhận khi `close[k]/peak_ref−1 ≤ −0.02` và `taker_buy_3m[k] ≤ 0.45`; entry `entry_ref=close[k]`, `opened_at=close_time[k]`, stop=`peak_ref×1.005`, TP=`entry_price×0.95`, `expires_at=min(opened_at+60', trigger_time+120')`.
- [ ] **P3-B3 — B expiry & missed:** hết 90' chưa xác nhận → `EXPIRED` (`NO_CONFIRM`); nến xác nhận bị lỡ quá `B_CONFIRM_MAX_LAG_SEC=30` (downtime) → `EXPIRED` (`MISSED_DATA`), không retro-entry; gửi `DUMP_CONFIRM` qua outbox khi xác nhận (nếu toggle bật, dedupe `DUMP_CONFIRM:{signal_id}`).
- [ ] **P3-B4 — Fill/exit engine:** xét nến sau nến entry theo thứ tự: (1) gap open (`open≥stop` → SL tại open; `open≤TP` → TP tại open); (2) không gap: cả stop & TP trong nến → SL trước; còn lại chạm stop/TP khớp mức đó; (3) nến `close_time==expires_at` chưa chạm → TIME tại close; `exit_price=exit_ref*(1+slip)`; chỉ xét nến sau entry; không giữ sau `trigger_time+120'`.
- [ ] **P3-B5 — Phí/funding/PnL:** `qty=notional/entry_price`; `fees_usd=notional*fee_rate*(1+exit_price/entry_price)`; funding theo `T` + `fundingIntervalHours`: với mỗi settlement `t_f ∈ (opened_at, closed_at]`, `funding_usd += qty×mark(t_f)×rate(t_f)` (dương = short nhận, âm = trả), lưu `funding_events`; `pnl_pct_gross=(entry_price−exit_price)/entry_price×100`; `fee_pct=fees_usd/notional×100`; `funding_pct=funding_usd/notional×100`; `pnl_pct_net=gross−fee_pct+funding_pct`; `pnl_usd=notional*net/100`; `slippage_usd` chỉ audit; không trừ slippage lần 2.
- [ ] **P3-B6 — MFE/MAE & sensitivity:** MFE/MAE clamp ≥0 từ entry_price hiệu dụng trên nến trong thời gian giữ; lưu `entry_ref_price`/`exit_ref_price`; bảng độ nhạy 0.10/0.25/0.50% tính xấp xỉ từ ref prices (ghi rõ xấp xỉ, giữ chân TP/SL gốc, không chạy lại state machine).
- [ ] **P3-B7 — Status/restart/cap:** `ARMED→OPEN→CLOSED|EXPIRED|CANCELLED`; OPEN replay nến thiếu từ `last_processed_bar` đúng thứ tự (không tạo trùng nhờ unique `(signal_id,strategy)`); trade ARMED/OPEN giữ HOT; delist → CANCELLED/meta; nếu `PAPER_MAX_OPEN_PER_STRATEGY>0` chạm cap → không tạo trade mới, ghi nhận skipped riêng để thống kê.
- [ ] **P3-B8 — Tùy chọn B filter:** mặc định tắt; nếu bật không mở B khi funding ≤ −0.2% hoặc basis ≤ −3% lúc xác nhận; ghi log riêng để so sánh.

#### P3-C. Stats, API & trang UI
- [ ] **P3-C1 — `stats.py` + API:** `/api/paper`, `/api/paper/summary`, `/api/stats/breakdown?dim=hour,mcap,score,vol_ratio,taker,funding`; KPI: tổng signal, số trade A/B, TP/SL/TIME/EXPIRED/CANCELLED, fill rate B, win rate, avg/median net, expectancy, profit factor, tổng PnL USD, chuỗi lỗ dài nhất, drawdown equity, MFE/MAE trung bình, so sánh A/B, bucket market cap (1–10M, 10–50M, 50–200M, 200–500M), giờ VN, score, vol, taker, funding/basis, chg_5m, độ nhạy slippage.
- [ ] **P3-C2 — Định nghĩa mẫu số:** win rate/expectancy/PF/DD chỉ trên trade **CLOSED**; EXPIRED/CANCELLED không tính vào win rate; báo cáo riêng B fill rate, expectancy theo signal (B không vào = 0), số skipped; `INCOMPLETE` loại khỏi tỷ lệ nhãn.
- [ ] **P3-C3 — Trang `/paper`:** tab A/B hoặc cột strategy; thẻ tổng quan; bảng ARMED/OPEN/CLOSED/EXPIRED/CANCELLED; exit reason, PnL gross/net, ref/effective prices, MFE/MAE; filter.
- [ ] **P3-C4 — Trang `/stats`:** bảng GROUP BY + biểu đồ cột CSS/SVG; phân bố nhãn; win rate/avg net theo bucket; A vs B; độ nhạy slippage; nút "Tính lại nhãn" (nếu làm) chỉ phân loại lại.
- [ ] **P3-C5 — Trang `/settings` + API GET/PUT `/api/settings`:** form sửa ngưỡng hợp lệ (validate range), lưu `app_settings`, hot-reload 10s; hiển thị health/rate-limit; nút Telegram test; không cho sửa hằng số `OUTCOME_HORIZON_MIN`; mọi thay đổi ghi log/updated_at.
- [ ] **P3-C6 — Signals page hoàn chỉnh:** hiển thị outcome/labels/returns/max up/max DD/cảnh báo + paper liên quan; filter ngày/nhãn/symbol; chi tiết signal.
- [ ] **P3-C7 — Daily digest (nếu bật):** 07:05 VN gửi tổng hợp số signal, tỷ lệ nhãn, PnL A/B, top 3 coin; không gửi tin rỗng; `dedupe_key=DAILY:{YYYY-MM-DD}`.

#### P3-D. My Account (tùy chọn, tắt mặc định)
- [ ] **P3-D1 — Guard & client:** `ENABLE_PRIVATE_ACCOUNT=false` mặc định; chỉ khi bật + có key read-only; HTTP client riêng allowlist endpoint GET tài khoản; chặn mọi POST/PUT/DELETE và endpoint ngoài allowlist; request qua cùng RateLimiter + reserve; không log key/signature.
- [ ] **P3-D2 — Sync & UI:** `account_sync` mỗi `PRIVATE_API_POLL_SEC=20`s (hoặc khi mở trang) lấy số dư, vị thế, lệnh mở, fill; lưu `my_trades`; trang `/account` + `/api/account/summary`, `/api/account/trades`; ẩn khi không bật; không dùng cho tín hiệu/paper.
- [ ] **P3-D3 — Test guard:** `test_account_guard.py` chặn POST/DELETE/endpoint lạ; không gọi Binance thật trong unit test.

### Checklist test
- [ ] `test_outcomes.py`: high/low nến kích hoạt **không** được tính (wick trước tín hiệu không tạo did_up); chỉ dùng close[t+k] cho returns; đỉnh rồi đáy sau đỉnh; low cùng nến đỉnh không tính trough; đỉnh ở nến cuối → max_dd=0, không XA giả; thiếu dữ liệu → PENDING; quá 240' vẫn thiếu → INCOMPLETE; xả sau 120' → không phải XA (BAY_TIEP/DI_NGANG tùy); tính đúng `dump_duration_min`, `time_to_peak_min`, `pump_duration_min`; biên đúng inclusive 5%/2%.
- [ ] `test_paper.py`: entry/exit hiệu dụng = ref ± slip; PnL net không trừ slippage 2 lần (case tay $100, phí 0.05%, slip 0.10%); funding sign (rate dương short nhận, âm short trả) và lịch 1h/4h/8h + T; đổi slip 0.25% recompute đúng từ ref; cùng nến chạm SL & TP → SL; gap vượt SL khớp open; gap dưới TP khớp open; A timeout close `t+60`; B xác nhận phút 80 → hard timeout `trigger_time+120'` (còn 40'); B arm quá 90' → EXPIRED; không trade nào giữ sau `trigger_time+120'`; B lỡ nến xác nhận quá `B_CONFIRM_MAX_LAG_SEC` → EXPIRED/MISSED_DATA, không retro-entry; B không dùng high/low tương lai; unique `(signal_id,strategy)`; cap max open báo skipped; MFE/MAE clamp ≥0.
- [ ] `test_account_guard.py`: chặn POST/DELETE/endpoint ngoài allowlist; request account qua cùng limiter (nếu bật).
- [ ] Stats tests: EXPIRED không vào win rate; B fill rate đúng; INCOMPLETE loại khỏi tỷ lệ nhãn; PnL tổng/lý do thoát đúng; `GET/PUT /api/settings` validate range, hot-reload; `OUTCOME_HORIZON_MIN` không sửa được.
- [ ] Fixture smoke P3: 5 cú COLLECT/ID/RECALL/HANA → A/B tạo trade, kết quả hợp lý (TP −5% hoặc SL/timeout), không giữ quá 120' từ trigger; outcome phần lớn XA/VUA_LEN_VUA_XA, mọi XA có dump trong cửa sổ; **ca âm HANA 19/12** không có XA cho xả 20:30 ngoài 120'; **ca âm 1000PEPE** mcap không sai hệ số.
- [ ] Integration: kill app giữa chừng có signal/OPEN/ARMED → restart không trùng alert/trade, OPEN replay đúng, ARMED không retro-entry, outcome tiếp tục; rút mạng 2 phút → WS/kline hồi, trade OPEN reconcile đúng.
- [ ] Đối chiếu tay ít nhất 3 trade mẫu (gồm 1 case qua funding, 1 case gap SL/TP) khớp PnL/outcome từng con số.

### Kết quả bàn giao
- Outcome engine + paper A/B + stats/API + các trang Signals/Paper/Stats/Settings hoàn chỉnh; My Account tùy chọn hoạt động/ẩn đúng; unit/integration/fixture đạt; checklist test có bằng chứng.

### Ghi chú
- **Không** cộng slippage lần 2; **không** dùng high/low nến trigger; **không** retro-entry B; **không** kéo dài horizon.
- Khi `PAPER_MAX_OPEN_PER_STRATEGY=0` (mặc định) mọi signal đều có A/B; nếu đổi >0 phải báo cáo số skipped riêng, không trộn vào win rate.
- Funding: không hardcode 4h; ưu tiên `T` + `fundingInfo`; lưu events.
- My Account không bắt buộc cho v1; nếu làm phải giữ tắt mặc định và test guard.

---

## P4 — Hardening, kiểm thử tải, soak & nghiệm thu v1

### Mục tiêu
Chứng minh hệ thống chạy ổn định 48–72h liên tục với dữ liệu thật, không crash/rò RAM/429/418, backup/restore OK, bảo mật đạt, các tiêu chí nghiệm thu v1 đạt.

### Giải thích
P4 không thêm tính năng mới; chỉ sửa lỗi, tăng độ bền, đo lường và xác nhận. Mọi thay đổi ở P4 phải nhỏ, có test và ghi chú lý do.

### Yêu cầu cụ thể
- [ ] **P4-01 — Test lỗi/edge:** mock WS bơm message lỗi/thiếu field/rác → parser sống; REST 5xx/timeout/429/418 → backoff đúng, không loop; BAPI lỗi/429/timeout → cache cũ, alert không bị chặn; DB restart giữa chừng → reconnect.
- [ ] **P4-02 — Restart & network:** kill -9 app giữa phiên có signal/OPEN/ARMED → khởi động lại không trùng alert/trade, trạng thái đúng, không retro-entry; rút mạng 2 phút rồi khôi phục → WS/kline tự hồi, trade OPEN replay đúng, signal/B quá lag không tạo hồi tố.
- [ ] **P4-03 — Rate limit thực tế:** log 24h/72h không 429/418; weight header thực tế nằm trong ngân sách; reserve còn; scheduler giảm tải đúng khi nhiều WARM/HOT; ARMED/OPEN không bị hạ tầng.
- [ ] **P4-04 — Hiệu năng/tài nguyên:** chạy 48–72h với dữ liệu Binance thật; `docker stats`: RAM app < 500MB–1GB, CPU ổn định; không vượt đĩa; log không phình; latency `trigger_time` (close nến) → `detected_at` → `notifications.sent_at`: p95 ≤ 20s với HOT/WARM, ≤ 90s với COLD.
- [ ] **P4-05 — Backup/restore:** cron backup hằng ngày (các bảng bắt buộc); test restore ít nhất 1 lần vào DB mới; xác nhận dữ liệu signals/paper/symbols/app_settings khôi phục đủ; script không lộ mật khẩu trong `ps`/log.
- [ ] **P4-06 — Bảo mật:** kiểm tra Basic auth toàn bộ route trừ `/api/healthz`; MySQL không publish; firewall/VPN/HTTPS khuyến nghị ghi README; secrets không bị log/commit; `.env` quyền 600; không có allowed endpoint giao dịch trong code/account guard.
- [ ] **P4-07 — Observability:** `/api/healthz` đủ DB/WS/poller/queue/jobs; `/metrics` debug; JSON log có job/symbol; cảnh báo log khi WS chết >5', queue kẹt, 429/418, cache BAPI >24h.
- [ ] **P4-08 — Dọn code:** không còn file rỗng ngoài dự kiến; xóa dead code/TODO không cần thiết; requirements/README cập nhật; `python -m compileall app` + full pytest xanh; `docker compose config` sạch.
- [ ] **P4-09 — Kiểm tra nghiệm thu v1:** checklist mục 12.3 bên dưới; ghi lại kết quả thực tế (số liệu 72h, ảnh/test output).

### Checklist test / nghiệm thu v1
- [ ] Web dashboard cập nhật ≤ 2 giây cho giá/funding; universe đúng tiêu chí mcap (đối chiếu tay 10 coin, có 1 coin hệ số 1000 như 1000PEPE).
- [ ] Mỗi signal hợp lệ → đúng 1 tin Telegram (mẫu đủ thông tin) trừ khi bị cap 20/giờ hoặc quá TTL (có `alert_status` rõ), không gửi coin ngoài universe/cooldown.
- [ ] Chạy liên tục tối thiểu 72h: không crash, không 429/418, không mất nến đã đóng (số nến/symbol/ngày ≈ 1440 trừ bảo trì).
- [ ] Mọi con số PnL/outcome khớp tay ≥3 trade mẫu (gồm case funding + gap SL/TP); slippage không bị trừ hai lần.
- [ ] `docker compose up -d --build` từ máy sạch (có `.env`) dựng được toàn bộ hệ thống; backup/restore OK.
- [ ] Không trade OPEN/ARMED nào sống sau `trigger_time+120'`; không B-entry hồi tố sau downtime; `outcome_status` không còn PENDING quá `trigger_time+240'`.
- [ ] Không có dấu hiệu look-ahead trong outcome/paper (kiểm tra test + fixture nến trigger có wick lớn).

### Kết quả bàn giao
- Báo cáo soak 48–72h (uptime, RAM/CPU, weight/429, latency p95, số signal, lỗi); kết quả backup/restore; checklist nghiệm thu v1 đã ký; tag/commit v1.0 sẵn sàng chạy paper.

### Ghi chú
- Nếu 429/418 xảy ra: dừng tăng tải, kiểm tra weight/limiter/scheduler trước khi chạy lại soak; không che lỗi bằng cách tắt log/health.
- Không thêm tính năng mới ở P4 (ML, depth, multi-exchange, auto-trade…).

---

## P5 — Chạy paper 3–4 tuần & đánh giá quyết định

### Mục tiêu
Chạy forward paper tối thiểu 3–4 tuần (kéo dài nếu chưa đủ mẫu), thu đủ mẫu A/B/outcome, đánh giá khách quan; quyết định có nên dùng làm radar/quy tắc hay không theo tiêu chí §13, không overfit.

### Giải thích
Mục tiêu của radar không phải “hứa edge” mà đo trung thực: sau tín hiệu bơm coin xả hay bay tiếp; short máy móc A/B có sống sau phí/slippage không. Trong P5 không đổi tham số liên tục; mỗi thay đổi phải ghi log và chạy lại đủ mẫu.

### Yêu cầu cụ thể
- [ ] **P5-01 — Khởi động paper:** deploy v1 đã nghiệm thu; xác nhận `.env` production an toàn, backup cron, health xanh, Telegram nhận tin test.
- [ ] **P5-02 — Theo dõi hằng ngày:** checklist §15.1: web health/weight; Signals hôm qua; Telegram đúng giờ/không trùng; Paper không có OPEN kẹt >60'/ARMED >90'/OPEN sau 120' kể từ trigger; ghi chú bất thường.
- [ ] **P5-03 — Theo dõi hằng tuần:** lưu báo cáo Stats: số signal/alert/ngày theo giờ VN; tỷ lệ nhãn (chỉ DONE, loại INCOMPLETE); median max_up, max_dd, leg_duration, time_to_peak, dump_duration; A/B: số lệnh, win rate (CLOSED), avg net, expectancy, PF, tổng PnL USD, exit reasons, MFE/MAE, B fill rate/expectancy theo signal, độ nhạy slippage 0.10/0.25/0.50; bucket mcap/score/vol/taker/chg/funding/giờ.
- [ ] **P5-04 — Ghi nhận thủ công (nếu có):** nhật ký lệnh bạn tự vào sau alert (thời gian, coin, giá vào/ra, lý do) để đối chiếu A/B; không gộp vào PnL paper.
- [ ] **P5-05 — Không thay đổi tùy tiện:** khóa tham số trong đợt đánh giá; nếu phát hiện bug phải sửa, ghi rõ ngày/lý do, đánh dấu mốc dữ liệu trước/sau; không “vặn tham số” cho đẹp.
- [ ] **P5-06 — Đủ mẫu trước kết luận:** tối thiểu **3–4 tuần** VÀ **≥100 trade A CLOSED** VÀ **≥30 trade B đã vào lệnh (CLOSED)**. Chưa đủ → chỉ báo cáo sơ bộ, kéo dài paper; không kết luận có/không edge.
- [ ] **P5-07 — Báo cáo quyết định:** áp tiêu chí §13.2:
  - Quan sát: `(XA + VUA_LEN_VUA_XA)` trên DONE ≥45% và median max_dd ≤ −5% → alert đủ tốt để canh tay.
  - Quy tắc: expectancy net >0 (CLOSED) với slippage mặc định, PF ≥1.2, dương ở ≥2/3 giai đoạn, không phụ thuộc 1–2 lệnh lãi lớn.
  - A âm, B gần hòa/dương → giữ alert PUMP + DUMP_CONFIRM, bỏ ý định short theo A.
  - Cả hai âm rõ sau đủ mẫu → không dùng giao dịch thật; giữ radar nghiên cứu, chỉnh điều kiện có kỷ luật rồi forward-test lại từ đầu.
- [ ] **P5-08 — Trước khi cân nhắc tiền thật (nếu bao giờ):** vốn rất nhỏ, không đòn bẩy cao, luôn có stop, hiểu rủi ro trượt giá/thanh lý/squeeze; kế hoạch này không phải lời khuyên đầu tư.

### Checklist test / đánh giá
- [ ] Đủ điều kiện mẫu (3–4 tuần + ≥100 A closed + ≥30 B closed) hoặc ghi rõ lý do kéo dài.
- [ ] Báo cáo tuần đầy đủ chỉ số, có ngày cắt dữ liệu và phiên bản cấu hình.
- [ ] Kiểm tra chéo 3 trade ngẫu nhiên với dữ liệu Binance/nến thô (không phải backtest, chỉ audit).
- [ ] Không có thay đổi tham số chưa ghi log trong kỳ đánh giá.
- [ ] Kết luận rõ ràng: giữ radar / thử quy tắc nào / không dùng tiền thật; kèm dữ liệu hỗ trợ.

### Kết quả bàn giao
- Báo cáo đánh giá cuối kỳ (Markdown trong `docs/` hoặc file riêng): mẫu, KPI, nhãn outcome, A/B, bucket, độ nhạy slippage, hạn chế, quyết định tiếp theo; nhật ký thay đổi cấu hình (nếu có).

### Ghi chú
- 3–4 tuần có thể rơi vào một chế độ thị trường; kết quả quá khứ không đảm bảo tương lai.
- Paper là cận trên lạc quan (không mô phỏng độ sâu sổ lệnh/thanh lý/spread thật); luôn xem slippage 0.25–0.50%/chiều.
- Không đánh giá edge trên vài chục lệnh/vài ngày; không thêm ML/depth/multi-exchange trước khi v1 ổn định và đủ dữ liệu.

---

## Phụ lục A — Ma trận test tối thiểu theo module

| File test | Phạm vi bắt buộc | Trạng thái |
|---|---|---|
| `test_indicators.py` | công thức, units, median loại 5 nến, guard chia 0, score clamp | [ ] |
| `test_universe.py` | underlyingType COIN, multiplier, nguồn giá/mcap, hysteresis, CORE/UNKNOWN_WATCH | [ ] |
| `test_token_info.py` | Alpha/spot parse, duplicate chain, offline/fullyDelisted, cache payload/lỗi | [ ] |
| `test_leg.py` | 240 nến gồm t, duration close-time, grind loại, leg ngắn pass, new-leg >= | [ ] |
| `test_signals.py` | điều kiện, cooldown trigger_time, latency, unique, cap FIFO, flags, score | [ ] |
| `test_outcomes.py` | loại nến trigger, peak/trough sau đỉnh, returns, label, INCOMPLETE, biên | [ ] |
| `test_paper.py` | A/B state, entry/exit ref/effective, gap/SL-first, timeout, funding lịch, PnL không trùng slippage, cap | [ ] |
| `test_ratelimit.py` | bucket, reserve, priority, concurrency, 429/418, account chung limiter | [ ] |
| `test_account_guard.py` | allowlist GET tài khoản, chặn POST/DELETE/endpoint lạ | [ ] |
| `test_telegram_format.py` | format HTML ≤4096, escape, dedupe_key, TTL, retry/backoff | [ ] |

## Phụ lục B — Lệnh kiểm tra nhanh

```bash
# Compile & test (khi đã có code)
python -m compileall app
pytest -q

# Docker
docker compose config
docker compose up -d --build
docker compose logs -f app
curl -i http://127.0.0.1:8080/api/healthz

# MySQL
docker compose exec mysql mysql -uapp -p"$MYSQL_PASSWORD" pumpshort -e "SHOW TABLES;"

# Kiểm tra nến/symbol/ngày (ví dụ sau khi có dữ liệu)
docker compose exec mysql mysql -uapp -p"$MYSQL_PASSWORD" pumpshort -e "
SELECT symbol, COUNT(*) n FROM klines_1m WHERE open_time >= UNIX_TIMESTAMP(UTC_DATE() - INTERVAL 1 DAY)*1000 GROUP BY symbol ORDER BY n ASC LIMIT 10;"
```

## Phụ lục C — Mẫu ghi log thay đổi cấu hình (điền trong P5)

| Ngày (VN) | Người | Tham số | Cũ → Mới | Lý do | Ảnh hưởng dữ liệu từ mốc nào | Đã chạy lại đủ mẫu? |
|---|---|---|---|---|---|---|
|  |  |  |  |  |  |  |

## Phụ lục D — Checklist “không làm”

- [ ] Không thêm đặt lệnh thật/API giao dịch/DCA/martingale/gồng lỗ.
- [ ] Không dùng nguồn ngoài Binance (CoinGecko/CMC/…).
- [ ] Không dùng nến đang chạy cho tín hiệu/outcome/paper.
- [ ] Không dùng high/low nến trigger cho outcome.
- [ ] Không cộng slippage hai lần; không đánh giá win rate gồm EXPIRED.
- [ ] Không hạ chuẩn/đổi ngưỡng giữa kỳ để làm đẹp kết quả.
- [ ] Không thêm ML, orderbook L2, đa sàn, backtest engine trong v1.
- [ ] Không commit `.env`, secret, backup; không log key/token.
