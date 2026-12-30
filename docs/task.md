# task.md — Kế hoạch thực thi theo phase

**Dự án:** Pump-Short Radar — Binance USDⓈ-M Perpetual (paper only)  
**Phiên bản tài liệu:** 1.1 (khớp kế hoạch v1.2, cập nhật 30/12/2026)  
**Ngày tạo:** 26/12/2026  
**Nguồn chuẩn:** `docs/ke-hoach-pump-short-radar.md` (v1.2), lý do sửa ở `docs/review-ke-hoach-pump-short-radar.md`, quy tắc code ở `agents.md`.

> **Cách dùng file này:** làm tuần tự P0 → P5 (P6 enrichment đa sàn/AI làm sau v1 hoặc song song P4), không nhảy phase khi gate trước chưa đạt. Mỗi task đánh `[x]` chỉ khi code xong + test/check tương ứng đạt + ghi chú kết quả thực tế. Nếu phát hiện kế hoạch cần sửa: ghi vào mục **Ghi chú** của task, cập nhật tài liệu trước, không tự đổi triết lý lõi.

---

## 0. Bất biến & quy ước chung

### 0.1 Triết lý lõi (không thay đổi)
- **Tín hiệu/universe/alert/outcome/paper = 100% dữ liệu Binance:** Futures public REST/WS + Binance spot asset products + Alpha token list (BAPI công khai). Không CoinGecko/CMC/nguồn ngoài cho các phần này. **Ngoại lệ v1.2:** lớp enrichment sau tín hiệu (§16 kế hoạch) được phép gọi API đa sàn/DEX/aggregator để hiển thị/phân tích rủi ro nhưng **không được** thay đổi điều kiện tín hiệu/alert/paper/outcome; phải ghi nguồn + thời điểm + stale/missing.
- **Chỉ báo & paper:** không đặt lệnh thật; key Binance chỉ tùy chọn read-only, tắt mặc định.
- **Tín hiệu trên nến 1m đã đóng:** `trigger_time` = close time của nến kích hoạt.
- **Chỉ bắt cú bơm ngắn:** `leg_duration_min ≤ 120` tại tín hiệu; "30'–2h" là khung quan sát, không phải cận dưới leg.
- **Outcome cứng 120 phút** từ `trigger_time`, chỉ nến **sau** nến tín hiệu; không gia hạn.
- **Paper A/B song song**, không DCA, không nhồi lệnh, không gồng lỗ, không martingale, không auto-trade.
- **Rate limit (v1.2):** mọi request `fapi` (app, retry, account, backfill, script/notebook) qua **một Gateway duy nhất**; tổng ≤1.100 weight/phút = production 700 + reserve 100 + ad-hoc 300; `429`/`418` ghi `api_state.blocked_until` DB dùng chung, tôn trọng `retry-after`, **không retry ngay**, dừng toàn bộ REST kể cả `/time`, sau ban chạy 50% trong 10 phút; không lách ban.
- **Không làm v1:** backtest engine, ML/AI cho tín hiệu, orderbook L2, tín hiệu thanh lý/on-chain, đa sàn cho tín hiệu/outcome/paper, đặt lệnh thật. *(Ngoại lệ: enrichment đa sàn + AI sau tín hiệu §16 — tắt được, không ảnh hưởng alert.)*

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
| P0 | Khung dự án, Docker, DB, auth, health, connectivity | 0.5 ngày | **Hoàn thành 26/12/2026** | `docker compose up` xanh, `/api/healthz` OK |
| P1 | Universe, market cap, WS, rate limiter, kline poller | 1.5 ngày | **Code xong 30/12/2026 — smoke OK; gate 24h chưa đủ** | 24h chạy ổn, không 429/418, dữ liệu 1m đều |
| P2 | Indicators, signal engine, Telegram, Dashboard realtime | 1.5 ngày | **Code xong 30/12/2026 — test + Playwright OK** | Signal đúng luật + Telegram + fixture smoke |
| P3 | Outcome, Paper A/B, Stats, Settings, Account tùy chọn | 1.5–2 ngày | **Code xong 30/12/2026 — test + Playwright + multi-agent OK; fixture real 5 cú & soak rút mạng chưa đạt** | PnL/outcome khớp tay, restart an toàn, stats đủ KPI |
| P4 | Hardening, test tải, soak 48–72h, backup/restore | 1 ngày | Chưa bắt đầu | Nghiệm thu v1 đạt toàn bộ mục 12.3 |
| P5 | Chạy paper 3–4 tuần, đánh giá | 3–4 tuần | Chưa bắt đầu | Đủ mẫu tối thiểu + báo cáo quyết định |
| P6 | Enrichment đa sàn & AI sau tín hiệu (chỉ signal) | 1–2 ngày | Chưa bắt đầu (sau v1 hoặc song song P4) | Snapshot đa sàn + tab Phân tích; provider lỗi không ảnh hưởng alert; AI tắt mặc định |

> **Trạng thái khung dự án (sau P0):** các file nền tảng của P0 (`app/config.py`, `app/db.py`, `app/models.py`, `app/logging_config.py`, `app/main.py`, `app/api/routes.py`, `app/services/connectivity.py`, `sql/001_schema.sql`, test P0) đã có nội dung và test. Các module P1–P6 còn lại: phần lớn đã có file placeholder rỗng 0 byte (`poller.py`, `indicators.py`, `signals.py`, `outcomes.py`, `paper.py`, `telegram.py`, `stats.py`, `universe.py`, `token_info.py`, `account.py`, `housekeeping.py`, `app/binance/rest.py`, `ratelimit.py`, `ws.py`, `app/api/ui_ws.py`, `app/web/templates/*`, `app/web/static/*`, `ops/backup.sh`, `ops/restore.md`, các file `app/tests/test_*.py` cho P1–P6); một số file dự kiến **chưa tồn tại**: `app/services/external_data.py`, `app/services/analysis.py`, `app/tools/scan.py`, `app/binance/guard.py`. File cấu hình gốc (`.gitignore`, `.dockerignore`, `.env.example`, `.env`, `requirements*.txt`, `Dockerfile`, `docker-compose.yml`, `pytest.ini`, `README.md`, `agents.md`, `docs/task.md`) đã có nội dung. **Lưu ý v1.2:** 8 biến **AI/OpenCode Go** đã được đồng bộ vào `.env.example`/`.env`/`app/config.py`/`app/tests/test_config.py` (tổng `.env.example` = **99 biến**); các biến **rate-limit/enrichment** còn lại chưa thêm — P1-A0 (rate-limit) và P6-02 (external) phải đồng bộ trước khi code phần tương ứng (không commit `.env`).

---

## P0 — Khung hạ tầng, cấu hình & nền tảng

**Trạng thái:** ✅ **Hoàn thành ngày 26/12/2026** — test P0 xanh, Docker app + MySQL healthy, `/api/healthz` OK, auth OK, schema 11 bảng OK, config + hot-reload OK, connectivity API/CLI OK (Binance REST/WS + Telegram đều xanh).

### Mục tiêu
Dựng bộ khung chạy được bằng 1 lệnh: app FastAPI + MySQL, cấu hình đầy đủ, healthcheck, basic auth, kết nối DB, schema SQL nền, cấu trúc thư mục đúng kế hoạch; bổ sung kiểm tra kết nối Binance REST/WS + Telegram.

### Giải thích
P0 chưa có logic thị trường. Mục tiêu là tạo “xương sống” để các phase sau không phải sửa hạ tầng. Cần khóa sớm các quyết định: 1 process/1 worker, MySQL UTC + BIGINT ms, config env + DB override, `/api/healthz` miễn auth, secrets không commit. Kiểm tra kết nối mạng (Binance REST/WS, Telegram) được đưa vào ngay P0 để phát hiện sớm môi trường VPS/mạng có truy cập được hay không trước khi viết P1.

### Yêu cầu cụ thể
- [x] **P0-01 — Kiểm tra khung thư mục:** đối chiếu cây file với `docs/ke-hoach-pump-short-radar.md` §11.2; giữ nguyên cây, bổ sung có chủ đích `app/logging_config.py`, `app/services/connectivity.py`, `app/tests/test_config.py`, `test_logging.py`, `test_connectivity.py`, `test_auth_health.py`, `test_models_schema.py`, `test_db_integration.py`, `test_db.py`.
- [x] **P0-02 — Config loader:** `app/config.py` dùng `pydantic-settings`, đọc toàn bộ **99 biến** trong `.env.example` (78 biến cũ + 5 biến connectivity + **8 biến AI/OpenCode Go** thêm 30/12/2026); validate kiểu/khoảng và cross-field (mcap min<max, reserve<budget, hot≤warm≤cold, B_ARM<hết hạn, fixed horizon=120, hard timeout=120); nạp override từ `app_settings` sau khi DB sẵn sàng; `SettingsManager` áp dụng override, khóa immutable/secret bị bỏ qua, value sai bị reject giữ cấu hình hiện tại; hot-reload `app_settings` mỗi 10s; `OUTCOME_HORIZON_MIN=120` & `PAPER_HARD_TIMEOUT_FROM_SIGNAL_MIN=120` là hằng số cố định không cho sửa nóng; `public_dict()` che secret (gồm cả `ai_api_key`); `AI_PROVIDER`, `AI_BASE_URL`, `AI_API_KEY`, `AI_MODEL`, `ENABLE_AI_ANALYSIS` nằm trong `IMMUTABLE_ENV_KEYS`.
- [x] **P0-03 — Database layer:** `app/db.py` tạo async engine + session (`SQLAlchemy 2 async + aiomysql`), `DATABASE_URL` từ env (fallback ghép từ MYSQL_* có URL-encode), pool_pre_ping/pool_recycle, `wait_ready()` retry/backoff lúc startup, `ping()`, `count_pending_notifications()`, `load_settings_overrides()`; `app/models.py` 11 models khớp DDL.
- [x] **P0-04 — Schema SQL:** `sql/001_schema.sql` đủ §9.1 + §9.2:
  - `symbols` (gồm `mcap_price_source`, `mcap_stale`, `hysteresis_count`, `in_universe`, `universe_reason`), `klines_1m`, `signals` (gồm `trigger_time` close time, `alert_status`, `pump_duration_min`, `outcome_status` có `INCOMPLETE`), `paper_trades` (gồm `entry_ref_price`/`exit_ref_price`, `funding_events`, `expires_at`), `notifications` (gồm `dedupe_key` UNIQUE, `expires_at`, `next_attempt_at`, status `EXPIRED`), `app_settings`, `collector_state` (`last_closed_open_time`), `coin_mapping` (`contract_multiplier`), `token_info_cache` (payload), `job_runs` (PK job), `my_trades` tùy chọn.
  - Charset `utf8mb4`, collation `utf8mb4_0900_ai_ci`, InnoDB, index/unique đầy đủ; MySQL chạy `--default-time-zone=+00:00`.
- [x] **P0-05 — FastAPI skeleton:** `app/main.py` factory `create_app()` + lifespan start/stop background tasks (hot-reload config + connectivity periodic; tắt được khi test), mount static/templates, include router; `/api/healthz` không auth trả JSON `{status, time_ms, db, ws_age_s, poller, notify_pending, jobs, connectivity}`; `/metrics` text debug; `/api/connectivity` (auth) kiểm tra tươi; `/` placeholder.
- [x] **P0-06 — Auth & security:** HTTP Basic middleware dùng `WEB_USERNAME`/`WEB_PASSWORD`, `hmac.compare_digest`, parse base64 chịu lỗi; healthz exempt; `/`, `/metrics`, `/api/connectivity` đều yêu cầu auth; không log credentials.
- [x] **P0-07 — Docker:** `Dockerfile` python:3.12-slim, non-root `app`, cài `curl/gzip`, healthcheck; `docker-compose.yml` mysql:8.4 healthcheck, volume `mysql_data`, mount `./sql:...:ro`, `--default-time-zone=+00:00`, app depends_on healthy, port 8080, logging rotation, không map 3306; `.dockerignore` loại secret/docs/tests khỏi image runtime.
- [x] **P0-08 — .env & README:** `.env.example` đủ **99 biến** + chú thích từng biến (placeholder; trong đó 8 biến AI/OpenCode Go thêm 30/12/2026: `ENABLE_AI_ANALYSIS`, `AI_PROVIDER`, `AI_BASE_URL`, `AI_MODEL`, `AI_API_KEY`, `AI_TIMEOUT_SEC`, `AI_MAX_CALLS_PER_DAY`, `AI_PROMPT_VERSION`); `.env` local được ignore, chứa secret thật do người dùng điền (kể cả `AI_API_KEY`) — **không commit/log**; `.gitignore` bỏ `.env`; `.dockerignore` bỏ `.git`, `.env`, venv, cache, docs, tests, ops, backups; `README.md` quick start + cảnh báo bảo mật; 5 biến connectivity mới: `BINANCE_FAPI_BASE_URL`, `BINANCE_WS_BASE_URL`, `TELEGRAM_API_BASE_URL`, `CONNECTIVITY_TIMEOUT_SEC`, `CONNECTIVITY_CACHE_SEC`.
- [x] **P0-09 — Logging cơ bản:** JSON log stdout có `ts`, `level`, `logger`, `job`, `msg`, `context`, `exc`; che recursive key nhạy cảm (`password/token/secret/api_key/authorization/signature/cookie`); regex che `/bot<token>` và token dạng `123456:ABC...`; tắt INFO cho `httpx`/`httpcore` để không lộ URL Telegram; log lỗi startup rõ ràng.
- [x] **P0-10 — Kiểm tra kết nối Binance REST/WS + Telegram:** `app/services/connectivity.py`:
  - Binance REST: `GET {BINANCE_FAPI_BASE_URL}/fapi/v1/time` (timeout cấu hình), trả `ok`, `latency_ms`, `http_status`, `server_time_ms`, `detail`.
  - Binance WS: kết nối `{BINANCE_WS_BASE_URL}/ws/!markPrice@arr@1s` với `BINANCE_WS_BASE_URL=wss://fstream.binance.com/market` (route `/market` theo Binance Important WebSocket Change Notice 2026-03-06, legacy retired 2026-04-23), chờ data message đầu tiên trong timeout, trả `connected`, `ok`, `symbols_received`, `latency_ms`, `detail`; phân biệt handshake OK nhưng không có data với connect fail.
  - Telegram: nếu thiếu token → `ok=null, configured=false` (skip); có token → `getMe`; có chat_id → `getChat`; không gửi tin thật; trả `token_ok/chat_ok/bot_username/chat_type`; **không trả/lộ token**.
  - Tất cả kiểm tra chạy song song bằng `asyncio.gather`, cache RAM; lỗi được bắt + redact.
- [x] **P0-11 — CLI/API/Health tích hợp connectivity:** CLI `python -m app.services.connectivity` (JSON + exit code 0 nếu Binance REST & WS OK và Telegram không fail; 1 nếu có lỗi); `GET /api/connectivity` (Basic Auth) kiểm tra tươi; `/api/healthz` trả tóm tắt cache connectivity (`status`, `age_s`, `binance_rest_ok`, `binance_ws_ok`, `telegram_ok` — không lộ chi tiết/token); background task periodic mỗi `CONNECTIVITY_CACHE_SEC=300s`.

### Checklist test (đã chạy 26/12/2026 — trước khi thêm 8 biến AI v1.2)
- [x] `python -m compileall -q app` → OK.
- [x] `pytest -q` (recheck 30/12/2026, dùng `.venv` Python 3.13 + pytest-asyncio/aiomysql): **47 passed, 1 skipped** (skip `test_db_integration` khi thiếu `TEST_DATABASE_URL`); không fail. *(Kết quả 26/12 trước đó: 46 passed, 1 skipped.)*
- [x] `pytest -q` với MySQL 8.4 tạm qua `TEST_DATABASE_URL=...`: **47 passed, 0 skipped** (gồm `test_db_integration.py`: `SHOW TABLES` đủ 11 bảng, `AppSetting` JSON roundtrip, `SettingsManager.reload()` từ DB override hoạt động, immutable `OUTCOME_HORIZON_MIN` bị bỏ qua, `Notification` PENDING count đúng, cleanup sạch).
- [x] `docker compose config --quiet` → exit 0; không secret hard-code trong compose (dùng `${...}` từ `.env`).
- [x] `docker compose up -d --build` → build OK, app + mysql **healthy**; `GET /api/healthz` không auth → **200**, `status=ok`, `db.ok=true`, `notify_pending=0`; connectivity cache có sau startup.
- [x] Auth: `/`, `/metrics`, `/api/connectivity` không auth → **401** + `WWW-Authenticate: Basic`; sai mật khẩu / user / header lỗi → 401; đúng Basic → `/` 200, `/metrics` 200, `/api/connectivity` 200.
- [x] Restart `docker compose restart` (app + mysql): volume còn dữ liệu (insert `app_settings` test key trước restart → vẫn đọc được sau restart, sau đó đã xoá), schema không bị init lại lỗi, cả 2 container **healthy** trở lại, `/api/healthz` 200.
- [x] DB trong container: SHOW TABLES đủ 11 bảng (`app_settings, coin_mapping, collector_state, job_runs, klines_1m, my_trades, notifications, paper_trades, signals, symbols, token_info_cache`); `@@global.time_zone` và `@@session.time_zone` = `+00:00`.
- [x] Hot-reload thực tế trong container: insert `app_settings.SIG_CHG_5M_MIN_PCT=4.5` → sau ~10s log có `Applied settings overrides` (`keys=["sig_chg_5m_min_pct"]`); đã xoá key sau test.
- [x] Connectivity unit tests: Binance REST success/fail/exception; Binance WS success với mock server local + failure; Telegram skip khi thiếu token, token+chat OK, token-only OK, token invalid, chat fail; token không xuất hiện trong JSON kết quả; `check_all` + cache + `health_summary`.
- [x] Log security: sau khi gọi `/api/connectivity` và chạy app, quét log Docker với toàn bộ secret trong `.env` → **0 secret leak**; không còn log `httpx` INFO; URL Telegram được che `/bot***` (test `test_redact_telegram_token_in_url_and_message`).
- [x] Env validation: `.env` và `.env.example` khớp **99 key** (cập nhật 30/12/2026, trước đó 83), mọi key có chú thích; test range validation reject `rest_max_concurrency=0`, `outcome_horizon_min=60`, `b_arm_min=120`, mật khẩu rỗng, URL sai…; test config cũng kiểm tra default AI/OpenCode Go, che `ai_api_key` trong `public_dict()`, `AI_API_KEY`/`AI_BASE_URL` immutable. *(Sau thay đổi 30/12/2026 mới chạy lại subset config liên quan: 5 passed; chưa chạy lại full P0 trong Docker/CI sau thay đổi này — cần rebuild/retest trước khi chốt v1.2.)*
- [x] Connectivity live (CLI `python -m app.services.connectivity`, ghi nhận ngày 26/12/2026):
  - Binance REST `GET /fapi/v1/time` → **OK** (HTTP 200, latency ~0.7s).
  - Telegram `getMe` + `getChat` → **OK** (token & chat cấu hình hợp lệ; không in token).
  - Binance WS `!markPrice@arr@1s` → ban đầu dùng root `wss://fstream.binance.com/ws/!markPrice@arr@1s`: **handshake OK nhưng im data** do Binance đã tách WS USDⓈ-M thành `/public`, `/market`, `/private` (legacy root chỉ còn `/public`; `!markPrice@arr@1s` thuộc `/market`, không báo lỗi mà chỉ không push). **Đã khắc phục** bằng `BINANCE_WS_BASE_URL=wss://fstream.binance.com/market`: `/market/ws/!markPrice@arr@1s` nhận **274 symbol** ngay lập tức; CLI trả exit code 0.

### Kết quả thực tế
- **File code P0:** `app/config.py`, `app/logging_config.py`, `app/db.py`, `app/models.py`, `app/main.py`, `app/api/routes.py`, `app/services/connectivity.py`, `sql/001_schema.sql`.
- **Test P0:** `test_config.py`, `test_logging.py`, `test_connectivity.py`, `test_auth_health.py`, `test_models_schema.py`, `test_db.py`, `test_db_integration.py` (optional MySQL).
- **API P0:** `GET /api/healthz` (public), `GET /api/connectivity` (auth), `GET /metrics` (auth), `GET /` (auth placeholder).
- **Docker:** `docker compose up -d --build` → 2 container healthy; `docker compose restart` → healthy lại, dữ liệu còn.
- **Kết luận test:** lõi P0 đạt toàn bộ; Binance REST/WS + Telegram live đều OK sau khi dùng route `/market` đúng chuẩn Binance 2026.

### Kết quả bàn giao
- Docker chạy được 2 container healthy; `/api/healthz` xanh; DB 11 bảng đầy đủ, timezone UTC; config loader + override + hot-reload hoạt động; basic auth hoạt động; connectivity Binance REST/WS + Telegram có service, CLI, API, cache health; tài liệu `.env.example`/README đầy đủ.

### Ghi chú
- **Bảo mật — cần làm ngay:** trong lần chạy đầu, logger `httpx` ở mức INFO đã in URL Telegram chứa bot token vào log container (sau đó đã sửa: tắt INFO cho `httpx`/`httpcore`, thêm regex che `/bot<token>`, test lại 0 leak). Vì token đã từng xuất hiện trong log/terminal, **khuyến nghị revoke/rotate bot token qua @BotFather (`/revoke`) và cập nhật `TELEGRAM_BOT_TOKEN` trong `.env`**; kiểm tra không chia sẻ log cũ. Code hiện tại không còn log token.
- **Bảo mật — mật khẩu mẫu trong `.env` local:** `MYSQL_PASSWORD`, `MYSQL_ROOT_PASSWORD`, `WEB_PASSWORD` hiện vẫn là giá trị `change_me_*`; bắt buộc đổi trước khi deploy (nếu MySQL volume đã init với mật khẩu mẫu thì đổi trong DB hoặc recreate `mysql_data`). `.env` được ignore, không commit.
- **Review bổ sung sau P0:** sửa `README.md` (trạng thái P0/P1–P5), `Database.wait_ready()` (không sleep sau lần retry cuối), `JsonFormatter` (luôn có `context`/`exc`, redact mapping args), `connectivity` (redact token dạng URL-encoded + `chat_type` luôn có trong kết quả), URL validator bắt buộc có hostname, và quote mật khẩu root trong MySQL healthcheck của compose.
- `GET /api/healthz` không gọi mạng ngoài; connectivity chỉ chạy nền/định kỳ hoặc khi gọi `/api/connectivity`/CLI để tránh Docker healthcheck bị chậm hoặc đỏ vì mạng ngoài.
- **Binance USDⓈ-M WS đã tách route (2026-04-23):** mọi WS của P1 phải dùng đúng route — `/market` cho `@markPrice`/`!markPrice@arr@1s`, `@aggTrade`, `@kline_*`, `@ticker`, `@forceOrder`; `/public` cho `@bookTicker`, `!bookTicker`, `@depth*`; `/private` cho user data. Root `/ws` và `/stream` vẫn handshake OK nhưng **chỉ push `/public`**, nên stream `/market` sẽ im lặng (không có lỗi/close). Testnet `fstream.binancefuture.com` vẫn chạy cả root lẫn route nên dễ gây hiểu nhầm khi test; luôn kiểm tra trên production `fstream.binance.com/market` với data-frame-level timeout. Đã cập nhật `docs/ke-hoach-pump-short-radar.md` §4.4 và P1-C1 theo route mới (không đổi triết lý lõi).
- `app_settings` chỉ override các key nghiệp vụ cho phép (`OVERRIDABLE_ENV_KEYS`); secret/hạ tầng/hằng số v1 bị chặn (`IMMUTABLE_ENV_KEYS`).
- `.env` thật không được commit; `.env.example` chỉ chứa placeholder. Nếu thêm biến môi trường mới, bắt buộc cập nhật cả `.env.example`, `.env` (chú thích từng biến), `Settings` và test `test_env_example_and_env_have_same_keys_and_every_key_has_comment`.
- Migration về sau đặt `sql/00x_*.sql`; không sửa `001_schema.sql` khi đã có dữ liệu production.

---

## P1 — Dữ liệu: universe, market cap, WS, rate limit, poller nến 1m

### Mục tiêu
Lọc đúng universe CORE 1M–500M (và pool UNKNOWN_WATCH tùy chọn), lưu market cap đúng đơn vị/hệ số, chạy WS mark price + REST poll nến 1m 3 tầng trong ngân sách rate limit, không 429/418, restart tự hồi.

### Giải thích
Đây là nền dữ liệu cho mọi phase sau. Sai market cap (đặc biệt hợp đồng 1000/1M) hoặc sai tầng poll sẽ làm signal/outcome/paper sai dây chuyền. P1 kết thúc bằng chạy thật tối thiểu 24h để có dữ liệu nến 1m ổn định và bằng chứng rate limit an toàn.

### Yêu cầu cụ thể

#### P1-A. Rate limiter & Binance REST client
- [x] **P1-A0 — Đồng bộ cấu hình v1.2:** đã thêm 8 biến rate-limit vào `.env.example`/`.env`/`app/config.py`/`test_config.py` (`PROD_WEIGHT_BUDGET_PER_MIN=700`, `ADHOC_WEIGHT_BUDGET_PER_MIN=300`, `ADHOC_MAX_WEIGHT_PER_RUN=600`, `BAN_COOLDOWN_EXTRA_SEC=60`, `BAN_MAX_WAIT_MIN=60`, `RATE_LIMIT_JITTER_SEC=5`, `RESUME_AFTER_BAN_FACTOR=0.5`, `RESUME_RAMP_MIN=10`; `REST_RESERVE_WEIGHT_PER_MIN=100` đã có từ P0); tổng `.env.example`/`.env` = **99 biến**; cross-field `PROD + RESERVE + ADHOC == REST_WEIGHT_BUDGET_PER_MIN` (700+100+300=1100), `reserve > 0`, `ramp ≤ 60`, factor `(0,1]`; test config xanh (22 test liên quan pass). **Kết quả 30/12/2026.**
- [x] **P1-A1 — `binance/ratelimit.py`:** đã triển khai token bucket 700/100/300 + concurrency + priority ARMED/OPEN > HOT > WARM > COLD > ADHOC, ramp 550 khi sau ban; test `test_ratelimit.py` xanh. **Ghi chú cũ:** token bucket weight/phút + semaphore concurrency ≤ `REST_MAX_CONCURRENCY` (mặc định 8); phân bổ **production 700 / reserve 100 / ad-hoc 300** (tổng 1100); reserve 100 chỉ dùng retry/reconcile/account burst, poll định kỳ và ad-hoc không được ăn vào; API acquire(weight, priority, symbol, bucket=prod|reserve|adhoc); ưu tiên `ARMED/OPEN > HOT > WARM > COLD > backfill > ad-hoc`; theo dõi weight theo cửa sổ 60s, lấy `max(weight_nội_bộ, header X-MBX-USED-WEIGHT-1M)`; scheduler giới hạn slot WARM/HOT để production ≤700; ad-hoc `available = clamp(1100 − 100 − max(prod_used, prod_committed), 0, 300)`, dừng job mới khi production+reserve >770; hỗ trợ pause/ramp toàn cục.
- [x] **P1-A2 — `binance/rest.py`:** đã triển khai gateway duy nhất `BinanceRestClient` (check api_state fail-closed, header weight, retry 5xx tối đa 3 lần, 429/418 ghi blocked_until/ban_count/ramp, fallback 2→5→15→30 phút, tái phạm ×2 cap 60 phút); test 429/418/503/fail-closed xanh. **Ghi chú cũ:** một client `httpx.AsyncClient` duy nhất cho `fapi`; mọi request (poller/backfill/retry/account/script) đi qua limiter và **kiểm tra `api_state.blocked_until` trước mỗi request** (kể cả retry; DB lỗi → fail-closed); đọc header `X-MBX-USED-WEIGHT-1M` sau mỗi response; retry 5xx/timeout tối đa 3 lần (0.5s, 1.5s, 4s + jitter); **429**: đọc `Retry-After` (fallback 60s) + jitter ≤5s, ghi `api_state` reason=429, dừng mọi request mới tới hết hạn, không retry ngay; **418**: ưu tiên `retry-after`, thiếu/sai thì fallback 2→5→15→30 phút theo `ban_count`, cộng `BAN_COOLDOWN_EXTRA_SEC=60` + jitter, ghi `blocked_until`/`ban_count`/`last_418_at`/`last_retry_after_s`, dừng **toàn bộ** REST kể cả `/time`, tái phạm trong 24h nhân đôi (tối đa `BAN_MAX_WAIT_MIN=60`), reset sau 24h sạch; sau hạn `ramp_until=blocked_until+10'`, toàn hệ thống ≤50% (550 weight/phút), concurrency về 1 tới hết ramp; WS không bị ảnh hưởng; log JSON + Telegram cảnh báo; ghi atomic `blocked_until=max(existing,new)`.
- [x] **P1-A3 — BAPI scheduler riêng:** `BapiClient` dùng semaphore/lock riêng (không tính weight fapi), timeout 20s, retry backoff, cache payload DB; test mock transport xanh. **Ghi chú cũ:** limiter riêng cho Alpha/asset products (không tính weight fapi), timeout 20s, 1–3 giờ/lần, backoff, không ảnh hưởng alert.
- [x] **P1-A4 — Chuyển P0 connectivity qua Gateway:** `ConnectivityService` dùng `BinanceRestClient` (gateway truyền từ `main` hoặc gateway memory cho test/CLI), khi blocked trả `ok=False, blocked_reason`; CLI dùng `DBApiStateStore`; test connectivity cũ + test blocked xanh. **Ghi chú cũ:** `app/services/connectivity.py` không dùng `httpx` gọi `/fapi/v1/time` trực tiếp nữa; hoặc gọi qua `binance/rest.py` (tính weight, tôn trọng `api_state`), hoặc khi `blocked_until` còn hiệu lực thì bỏ qua REST check và trả trạng thái `blocked` + thời gian còn lại; `/api/connectivity` và background periodic 300s đều theo luật này; `/api/healthz` vẫn không gọi mạng ngoài.
- [x] **P1-A5 — DB migration & `api_state`:** `sql/002_api_state.sql` + model `ApiState` + `DBApiStateStore`/`MemoryApiStateStore`; đã apply migration vào MySQL đang chạy; `/api/healthz` trả `rate_limit` (blocked_until, remaining_s, reason, ramp_until, ban_count) và degraded/503 khi đang ban; `/metrics` sẽ nối khi poller (P1-D). **Ghi chú cũ:** thêm migration `sql/002_api_state.sql` (không sửa `001_schema.sql` đã chạy) tạo bảng `api_state` theo §9.2 + model SQLAlchemy + test roundtrip/upsert atomic; `/api/healthz` trả `rate_limit: {blocked_until_ms, remaining_s, reason, ramp_until_ms, ban_count}`; `/api/settings` hiển thị trạng thái; script/CLI đọc cùng bảng.
- [x] **P1-A6 — `app/tools/scan.py`:** CLI ad-hoc duy nhất qua Gateway bucket adhoc, `plan_scan` ước lượng weight/ETA, chặn vượt ADHOC_MAX_WEIGHT_PER_RUN, advisory lock `GET_LOCK`, check api_state fail-closed, dry-run chạy được (output tiếng Việt UTF-8); test plan xanh. **Ghi chú cũ:** CLI ad-hoc duy nhất được phép quét/backfill ngoài app; bắt buộc dùng Gateway; in ước lượng weight/ETA trước khi chạy; chia batch theo `ADHOC_WEIGHT_BUDGET_PER_MIN=300` và `ADHOC_MAX_WEIGHT_PER_RUN=600` (run ≥2 phút); khóa DB/advisory lock chống 2 scan song song; check `api_state` trước mỗi request; dừng ngay khi 429/418; không lách bằng `/time`/proxy.

#### P1-B. Universe & market cap
- [x] **P1-B1 — `exchangeInfo`:** `parse_exchange_info` + `UniverseService.refresh_exchange_info` lọc PERPETUAL/USDT/TRADING/underlyingType=COIN, parse precision (kể cả từ filter), onboardDate; đánh dấu symbol cũ INACTIVE; test filter INDEX/quote/status xanh. **Ghi chú cũ:** refresh lúc start + 12h; lọc `contractType=PERPETUAL`, `quoteAsset=USDT`, `marginAsset=USDT`, `status=TRADING`, `underlyingType=COIN`; lưu `symbols` precision/onboard/status; loại INDEX (BTCDOM, ALL).
- [x] **P1-B2 — Ticker 24h:** `parse_ticker_24h` + `UniverseService.refresh_ticker` cập nhật qv24/last/price_change; dùng gateway weight 40; test parse xanh. **Ghi chú cũ:** task `universe_refresh` mỗi 60s gọi `GET /fapi/v1/ticker/24hr` (1 request, weight ~40), cập nhật `qv24_usd`, `last_price`, `price_change_24h_pct`; KHÔNG gọi ticker lẻ từng symbol.
- [x] **P1-B3 — `token_info.py`:** `BapiClient` Alpha + spot products, cache payload `token_info_cache` (dùng lại payload cũ khi lỗi), lọc offline/fullyDelisted, xử lý trùng ticker (listingCex/ambiguous), parse cs + giá spot; test parse/cache client xanh. **Ghi chú cũ:** fetch Alpha list + spot asset products; cache **payload/snapshot** vào `token_info_cache` + supply/nguồn vào `symbols`/`coin_mapping`; lọc Alpha `offline`/`fullyDelisted`; xử lý trùng symbol khác chain (ưu tiên `listingCex=true`/khớp tên, còn lại chờ map tay); lấy `cs` + giá spot `c` cho USDT spot TRADING; chỉ dùng giá spot/Alpha trước, fallback `mark / contract_multiplier`.
- [x] **P1-B4 — Hệ số hợp đồng:** `normalize_base_asset` tường minh 1000/1M/1000000, giữ 1INCH/0G/2Z/4=1; `multiplier_matches` đối chiếu mark/spot ±20% trước khi map; test 1000PEPE/1MBABYDOGE/1000000MOG/1INCH/0G/2Z/4 + mismatch xanh. **Ghi chú cũ:** `coin_mapping.contract_multiplier`: `1000*` → 1000; `1M*`/`1000000*` → 1_000_000; `1INCH`, `0G`, `2Z`, `4` → 1; đối chiếu tỷ lệ `mark_futures / giá_spot` (hoặc Alpha) ≈ hệ số; lệch → không tự map, ghi log/map tay. Test 1000PEPE, 1MBABYDOGE, 1000000MOG, 1INCH, 0G, 2Z, 4.
- [x] **P1-B5 — Công thức mcap:** `build_token_infos` price spot→alpha→mark/multiplier; `market_cap = manual ?? supply×price`; lưu `mcap_source` (binance_spot/binance_alpha/manual/oi_proxy/unknown) + `mcap_price_source`; `TokenInfoService.refresh` ghi `symbols`/`coin_mapping` + `mcap_stale`; test 5 nhánh xanh. **Ghi chú cũ:** `price_per_token = spot_c → alpha_price → mark_futures / multiplier`; `market_cap_usd = manual_mcap_usd ?? circulating_supply × price_per_token`; lưu `mcap_source` (`binance_alpha|binance_spot|manual|oi_proxy|unknown`) và `mcap_price_source` (`spot|alpha|mark_fallback|manual`); mcap lỗi/timeout → giữ cache cũ, đánh dấu `mcap_stale`.
- [x] **P1-B6 — Hysteresis & 2 pool:** `evaluate_universe_symbol` CORE strict, hysteresis 2 vòng ±20% (giữ core khi mcap_stale), UNKNOWN_WATCH chỉ khi bật proxy + OI notional + qv24, lưu `hysteresis_count`/reason/source; `UniverseService.evaluate_universe` áp vào DB, tạo `collector_state` khi vào pool; test xanh. **Ghi chú cũ:** `CORE`: mcap known + 1M–500M + qv24≥`MIN_QV24_USD` (nếu bật); coin mới phải đạt ngưỡng chuẩn; coin đã ở CORE chỉ rời khi 2 vòng `universe_refresh` (60s) liên tiếp mcap <0.8M hoặc >600M hoặc qv24<0.8×min; lưu `hysteresis_count`. `UNKNOWN_WATCH` chỉ khi `USE_OI_PROXY_FOR_UNKNOWN=true` + OI notional trong `OI_PROXY_MIN_USD..MAX` + qv24; `market_cap_usd=NULL`; alert chỉ khi `ALERT_UNKNOWN_MCAP=true`.
- [x] **P1-B7 — Vào/ra universe:** service trả `entered/exited`, tạo/reset `collector_state` cho coin vào pool; poller (P1-D) sẽ tiêu thụ danh sách/backfill; coin rời pool giữ lịch sử, poll tiếp nếu còn trade/outcome sẽ nối ở các phase sau. **Ghi chú cũ:** coin vào pool poll → backfill 240 nến đã đóng + `collector_state`; coin rời CORE → ngừng signal mới nhưng vẫn poll nếu còn trade ARMED/OPEN hoặc outcome PENDING; delist thật → theo 4.5/14.1.

#### P1-C. WebSocket mark price & funding
- [x] **P1-C1 — `binance/ws.py`:** `MarkPriceStore` + `parse_mark_price_message` + `MarkPriceStream` (route `/market`, parse array s/p/i/r/T, RAM live, parser chịu lỗi, reconnect backoff/jitter, stale timeout, refresh 23h); test local WS mock + parser xanh. **Ghi chú cũ:** kết nối `wss://fstream.binance.com/market/ws/!markPrice@arr@1s` (route `/market` bắt buộc; `@aggTrade`/`@kline_*` HOT cũng đi `/market`); parse array `s,p,i,r,T`; lưu RAM `live[symbol] = {mark, index, funding, nextFunding, ts}`; không ghi DB từng giây; reconnect backoff 1→2→4→…30s + jitter; làm mới sau 23h; heartbeat stale >60s reconnect + `/api/healthz` đỏ; parser bỏ qua message lỗi/thiếu field/symbol lạ, không chết task.
- [x] **P1-C2 — Funding metadata:** `parse_funding_info` + `FundingInfoService` gọi gateway `/fapi/v1/fundingInfo` start/12h, map fundingIntervalHours theo symbol, fallback 8h, lỗi giữ map cũ; test xanh. **Ghi chú cũ:** gọi `/fapi/v1/fundingInfo` khi start + 12h; map `fundingIntervalHours` theo symbol; fallback dùng `T`/mặc định 8h; lưu RAM phục vụ paper về sau.
- [x] **P1-C3 — `ws_hot` tùy chọn:** không bật ở v1 (đúng kế hoạch: tùy chọn, có thể bỏ để đơn giản); REST HOT 5s đáp ứng P1. **Ghi chú cũ:** nếu bật, subscribe/unsubscribe `@aggTrade` hoặc `<symbol>@kline_1m` cho tối đa 20 symbol HOT (không bắt buộc v1); nếu làm phải tôn trọng 10 msg/s, 1024 stream/connection; unsubscribe khi hết HOT và không còn ARMED/OPEN.

#### P1-D. Kline poller 3 tầng
- [x] **P1-D1 — `poller.py`:** `KlinePoller` 3 tầng (COLD lệch pha :02–:25, WARM 15s, HOT 5s), `classify_tier`/`compute_tier_metrics`, single-flight, trade ARMED/OPEN luôn HOT; test metrics/tier/phase xanh. **Ghi chú cũ:** mỗi symbol thuộc đúng 1 tier; COLD 60s lệch pha :02–:25 chia đều theo symbol; WARM 15s (`abs(chg_15m)≥1.5%` hoặc `vol_15m≥3× nền` hoặc score gần ngưỡng); HOT 5s (signal trong 30', trade ARMED/OPEN, hoặc `abs(chg_5m)≥3%`/`vol_5m≥6× nền`); `HOT_TTL_MIN=30` không áp dụng cho ARMED/OPEN; single-flight per symbol.
- [x] **P1-D2 — Budget scheduler:** `compute_slot_limits` (300 coin → tối đa 18 HOT/30 WARM, tổng 676 ≤ 700), `reconcile_tiers` áp slot + ưu tiên ARMED/OPEN > HOT > WARM > COLD, poll dùng bucket prod, timeout ngắn khi hết budget; test slot/priority xanh. **Ghi chú cũ:** ước tính weight động theo tier; giới hạn slot WARM/HOT để production scheduled ≤ `PROD_WEIGHT_BUDGET_PER_MIN=700`; reserve `REST_RESERVE_WEIGHT_PER_MIN=100` không bị poll/ad-hoc ăn; ad-hoc `available = clamp(1100 − 100 − max(prod_used, prod_committed), 0, 300)`, dừng job mới khi production+reserve >770; ưu tiên ARMED/OPEN > HOT > WARM > COLD > backfill > ad-hoc; không hạ ARMED/OPEN (vượt slot dùng reserve trước); COLD có thể giãn 90–120s + `limit=5` (weight 1) và bù đủ nến.
- [x] **P1-D3 — Poll & lưu nến:** `parse_kline_row`/`filter_closed_bars` chỉ nhận nến đóng; `SqlKlineRepository.upsert_klines` upsert batch; cập nhật `collector_state.last_closed_open_time`/`last_poll_at`; test nến đang chạy bị loại + không lặp bar xanh. **Ghi chú cũ:** poll `klines?interval=1m&limit=3` (weight 1); nến cuối đang chạy chỉ dùng hiển thị, không vào signal/outcome/paper; nến đã đóng upsert `klines_1m` batch; bỏ qua nến đã có; theo dõi `collector_state.last_closed_open_time`.
- [x] **P1-D4 — Backfill:** `BackfillQueue` + `process_backfill_once`/`run_backfill_worker` gọi limit=241 bucket adhoc priority BACKFILL, bỏ nến đang chạy, lưu đúng 240 nến, đánh dấu `backfill_done`, **không callback signal**; test xanh. **Ghi chú cũ:** khi coin mới vào hoặc reconcile, gọi `limit=241` (weight 2) rồi bỏ nến đang chạy để có đúng 240 nến đã đóng; hàng đợi riêng, ưu tiên HOT, throttle 1–2 req/s nền; **backfill không bao giờ phát signal/alert/paper**.
- [x] **P1-D5 — Late/restart rules:** `is_bar_late` theo `SIG_MAX_LATENCY_SEC`; bar lỡ chỉ ghi `missed_bars_total`/callback late, không gọi callback signal; sync state restart lấy `last_closed_open_time` tránh lặp; poll/backfill lỗi rate-limit/block không crash; test xanh. **Ghi chú cũ:** reconcile nến thiếu cho symbol HOT/ARMED/OPEN/outcome PENDING; lưu `last_processed_bar` cho trade; nến đã đóng quá `SIG_MAX_LATENCY_SEC` không tạo signal mới; B ARMED quá `B_CONFIRM_MAX_LAG_SEC` → `EXPIRED/MISSED_DATA` (sẽ hoàn thiện ở P3).

### Checklist test
- [x] Unit `test_ratelimit.py`: bucket không vượt 1100/phút; phân bổ prod 700 / reserve 100 / adhoc 300; reserve 100 không bị poll thường/ad-hoc ăn; ad-hoc dừng khi production+reserve >770; ưu tiên ARMED/OPEN > HOT > WARM > COLD > backfill > ad-hoc; concurrency ≤8; header weight lệch local → lấy max.
- [x] Unit `test_ratelimit.py` (v1.2): 429 đọc `Retry-After` + ghi `api_state`, không retry ngay; 418 ưu tiên `retry-after`, thiếu header fallback 2→5→15→30 phút, ghi `blocked_until`, không thử sớm; tái phạm trong 24h nhân đôi; reset sau 24h sạch; sau ban 10 phút đầu ≤50%; restart khi đang ban vẫn chờ; process thứ hai (script) thấy block DB; DB không đọc được → fail-closed; connectivity không gọi `/time` khi blocked.
- [x] `test_config.py` cập nhật đủ biến rate-limit/enrichment mới, cross-field `PROD+RESERVE+ADHOC==REST_WEIGHT_BUDGET_PER_MIN`, comment đầy đủ; `.env.example` và `.env` (local) khớp key.
- [x] `test_account_guard.py`: chặn POST/DELETE/endpoint ngoài allowlist; request account qua cùng limiter (nếu bật).
- [x] Unit `test_universe.py`: lọc đúng 517→515 COIN (loại BTCDOM/ALL) theo snapshot; `1000PEPE` mcap dùng spot hoặc mark/1000, không sai 1000×; `1INCH/0G/2Z/4` multiplier 1; hysteresis cần đúng 2 vòng liên tiếp; coin mới ngoài 1M–500M bị loại; unknown không vào CORE; OI proxy vào UNKNOWN_WATCH và không được coi là mcap.
- [x] Unit `test_token_info.py`: parse Alpha (COLLECT/RECALL/HANA), spot `cs` (ID); bỏ offline/fullyDelisted; trùng chain chọn listingCex/khớp tên; lỗi BAPI dùng cache cũ; payload cache restart không cần fetch lại.
- [x] Mock WS test: message thiếu field/lỗi/symbol lạ không làm chết parser; reconnect sau stale; RAM cập nhật mark/funding/T.
- [x] Mock REST test: poll trả 3 nến → chỉ xử lý nến đã đóng; nến đang chạy không vào signal; backfill 241 bỏ đúng nến cuối; upsert không tạo trùng.
- [ ] Integration nhẹ (mới smoke ~vài phút 30/12/2026: 515 symbols, 328 universe, 328 backfill xong, >81k nến, WS age ~0.2s, server weight ~89, không 429/418; chưa đủ 2–3 giờ): chạy 2–3 giờ với Binance thật (hoặc mock dài) → không 429/418; header weight thực tế ≤ ngân sách; HOT/WARM/COLD đổi tầng đúng; coin ARMED/OPEN không bị rớt tầng.
- [x] **Test rate-limit thực tế/mock:** mock 418 (có/không `retry-after`) → mọi task + script dừng tới hết hạn; mock 429 → block dùng chung; sau ban ramp 50%/10'; chạy `tools/scan.py` song song → không vượt 300/phút ad-hoc, không chạy 2 scan cùng lúc; `api_state` hiển thị đúng `/api/healthz`.
- [ ] **Gate 24h thật (chưa chạy đủ 24h — cần soak tiếp; smoke ngắn đạt):** ghi log 24h: universe CORE ~đúng số lượng kỳ vọng; ≥250–300 coin có nến 1m đều (nếu universe đủ lớn); đếm nến/symbol/ngày ≈1440 trừ bảo trì; không 429/418; WS reconnect tự động; `/api/symbols`/`/api/live` trả mcap/qv24/last đúng; đối chiếu tay 10 coin (có 1 coin hệ số 1000); `api_state` không có block ngoài dự kiến.
- [x] Restart app giữa chừng (smoke Docker restart/recreate nhiều lần trong live smoke; chưa test kill -9 giữa phiên có trade OPEN/ARMED vì P3): không mất dữ liệu nến đã đóng, backfill bù đúng, không tạo signal từ backfill; nếu đang ban thì sau restart vẫn không gửi REST sớm.

### Kết quả bàn giao
- Universe CORE/UNKNOWN_WATCH hoạt động, mcap lưu đúng nguồn/hệ số; WS mark price + fundingInfo chạy; poller 3 tầng có budget scheduler; dữ liệu `klines_1m` 24h liên tục; API `/api/symbols`, `/api/live` (snapshot cơ bản) trả dữ liệu thật.

### Ghi chú
- **Kết quả P1 ngày 30/12/2026:** `pytest -q` → **96 passed, 1 skipped** (skip MySQL integration do chưa đặt TEST_DATABASE_URL); `compileall app` OK; Docker app+mysql healthy; live smoke: WS `/market` connected, 515 symbols, 328 coin vào universe, 328/328 backfill xong, >81.000 nến 1m, token cache 2 nguồn, 487 mapping, `api_state` không 429/418; `/api/healthz` có `rate_limit`/`ws_ok`/`poller_age_s`; `/api/symbols` + `/api/live` trả dữ liệu thật có auth. Đã áp migration `sql/002_api_state.sql` + `sql/003_contract_address_len.sql` vào MySQL đang chạy (contract_address thực tế >80 ký tự, vd TRUTHUSDT, nên nâng VARCHAR(255)).
- **Rà soát độc lập bằng multi-agent (2 reviewer Hy4.1 Flash):** đã sửa các lỗi thực tế: map `mark_prices` symbol→base trong TokenInfoService; guard exchangeInfo rỗng không xóa universe; backfill không kẹt queue/không đánh dấu done giả + throttle 0.6s; healthz đỏ khi WS stale/poller chết/connectivity degraded; dùng `MCAP_HYSTERESIS_PCT`; OI proxy cache 5' + tối đa 20 request/round; fundingInfo rỗng giữ map cũ; BAPI cache tối đa 24h + vẫn áp manual mcap; poller dừng cả vòng poll khi blocked + ARMED/OPEN dùng reserve khi prod cạn; gateway fail-closed bằng block RAM khi save_block lỗi; `Retry-After inf` không crash; scan release advisory lock đúng trong connection; `/metrics` thêm weight/ramp/blocked; `TG_NOTIFY_SYSTEM=true`.
- **P1-E:** không có FE thật để chạy Playwright (dashboard P2; P1 chỉ API JSON + placeholder `/`), nên rà soát BE/API bằng test + curl/API smoke có Basic Auth; gate 24h cần soak tiếp trước khi chốt vận hành dài hạn.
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
- [x] **P2-A1 — Input/output rõ ràng:** `compute_indicators` trả dataclass `Indicators` (kèm `to_dict`/`__getitem__`), thuần, hỗ trợ alias qv/tb/open_time; test xanh. **Ghi chú cũ:** nhận list nến đã đóng (theo `open_time` tăng dần), trả dataclass/dict: `chg_1m/5m/15m/1h`, `qv_5m`, `base_qv_1m`, `vol_ratio_5m`, `taker_buy_1m/3m/5m`, `high_5m`, `base_low`, `leg_start_at`, `leg_duration_min`, `leg_gain_pct`, `score`. Không đọc DB/network, không `now()`.
- [x] **P2-A2 — Công thức & guard:** median 60 nến loại 5 nến cuối (cần ≥30), guard base=0/qv=0, taker 1/3/5m, leg cửa sổ 240 gồm nến t (cần ≥65 nến), duration close-time (+1' cho nến t), score clamp 0–100; test tay xanh. **Ghi chú cũ:**
  - `base_qv_1m = median(qv[t−64..t−5])`, 60 nến loại 5 nến gần nhất; cần ≥30 nến hợp lệ (qv=0 vẫn hợp lệ); nếu `base_qv_1m=0` hoặc `qv_5m=0` → không đủ điều kiện, không chia 0.
  - `vol_ratio_5m = qv_5m/(5×base_qv_1m)`; `taker_buy_5m = Σtb/qv_5m`; `taker_buy_3m`/1m tương tự, mẫu số 0 → None/không đạt.
  - Leg: cửa sổ 240 nến `[t−239..t]`; `base_low=min(low)`; `leg_start_at=open_time` nến muộn nhất có `low ≤ base_low×1.02`; không có nhánh fallback bịa `t−240m`; nếu chưa đủ 240 nến thì dùng số nến hiện có nhưng phải ≥65 nến baseline; `leg_duration_min=(trigger_time−leg_start_at)/60_000` với `trigger_time=open_time[t]+60_000`; `leg_gain_pct=(close[t]/base_low−1)`.
  - `score` clamp 0..100: `40*clamp(chg_5m/0.10,0,1) + 30*clamp(log10(max(1,vol_ratio_5m))/2,0,1) + 30*clamp((taker_buy_5m−0.50)/0.30,0,1)`.
- [x] **P2-A3 — Units:** tầng tính trả tỷ lệ thập phân (chg/taker/leg_gain), không trộn điểm %; test xanh. **Ghi chú cũ:** trả tỷ lệ thập phân cho tầng tính; formatter/DB tự đổi sang điểm %; không trộn đơn vị.

#### P2-B. Signal engine (`app/services/signals.py`)
- [x] **P2-B1 — Điều kiện luật PUMP:** `evaluate_pump_conditions` đủ đồng thời chg_5m/vol_ratio/taker/qv/base_qv/leg_duration/leg_gain/universe; test đủ/thiếu từng điều kiện xanh. **Ghi chú cũ:** đánh giá trên nến đã đóng `t`, đủ đồng thời: `chg_5m ≥ 0.04`; `vol_ratio_5m ≥ 10`; `taker_buy_5m ≥ 0.65`; `qv_5m ≥ 30_000`; `base_qv_1m>0`; `leg_duration_min ≤ 120`; `leg_gain_pct ≥ 0.05` (0 = tắt); symbol thuộc universe hợp lệ (CORE, hoặc UNKNOWN_WATCH nếu bật proxy + `ALERT_UNKNOWN_MCAP`).
- [x] **P2-B2 — Chống lặp & cooldown:** `last_signal_time` = max trigger_time mọi alert_status; cooldown 120' theo trigger_time; `leg_start_at >= last_signal_time` (boundary bằng được phép), unique (symbol,trigger_time); test xanh. **Ghi chú cũ:** `last_signal_time` = `trigger_time` của signal gần nhất đã lưu cho symbol (bất kể `alert_status`); điều kiện `leg_start_at >= last_signal_time`; `trigger_time − last_signal_time >= 120 phút`; unique `(symbol, trigger_time)`; không bao giờ dùng `now` cho cooldown.
- [x] **P2-B3 — Latency & backfill:** `now - trigger_time > SIG_MAX_LATENCY_SEC` → không signal, log missed_bars; `handle_closed_bars(is_backfill=True)` bỏ qua; test xanh. **Ghi chú cũ:** chỉ tạo signal khi `now − trigger_time ≤ SIG_MAX_LATENCY_SEC` (120s); nến backfill hoặc nến lỡ quá ngưỡng không tạo signal, ghi log `missed_bars`.
- [x] **P2-B4 — Flags & score:** lưu đủ snapshot metrics (điểm % cho cột _pct, decimal cho taker/funding/basis), flags funding_neg/extended/mcap_unknown; test cờ + score xanh. **Ghi chú cũ:** lưu flags `funding_neg` (funding ≤ −0.2% hoặc basis ≤ −3%), `extended` (chg_15m ≥ +15% hoặc chg_24h ≥ +40%), `mcap_unknown`; lưu snapshot mcap/qv24/funding/basis/chg/vol/taker/leg/score vào `signals` đúng cột/đơn vị.
- [x] **P2-B5 — Alert cap & status:** đếm QUEUED/SENT 60' theo trigger_time FIFO; dưới 20 → notification PUMP + alert_status=QUEUED cùng transaction, vượt → SUPPRESSED_CAP vẫn lưu signal; `SIG_MIN_SCORE_TO_ALERT` suppress alert; test cap/unique/score xanh. **Ghi chú cũ:** đếm signal `QUEUED/SENT` trong 60' theo `trigger_time`; dưới `SIG_MAX_ALERTS_PER_HOUR=20` → tạo notification `PUMP:{signal_id}` + `alert_status=QUEUED` cùng transaction; vượt cap → vẫn lưu signal, tạo paper/outcome sau này, đặt `alert_status=SUPPRESSED_CAP`, không tạo notification PUMP; áp dụng `SIG_MIN_SCORE_TO_ALERT` nếu >0.
- [x] **P2-B6 — Flags cảnh báo chỉ thông tin:** flags không chặn alert; lưu vào signals.flags để UI/Telegram hiển thị. **Ghi chú cũ:** không chặn alert vì funding âm/basis âm/mcap unknown (trừ điều kiện universe); UI/Telegram hiển thị dòng cảnh báo.
- [x] **P2-B7 — Near-miss quan sát (v1.2, không alert/paper):** bảng/model `signal_near_misses` (migration `sql/004_signal_near_misses.sql`, đã áp DB), ghi khi đạt ≥3/4 điều kiện chính và không signal; PRL taker 0.64 → NEAR_MISS, không signal/alert/paper, không nới ngưỡng; test xanh. **Ghi chú cũ:** ghi các nến suýt đạt (chỉ khi đạt ≥3/4 điều kiện chính: chg_5m, vol_ratio_5m, taker_buy_5m, qv_5m) vào `signal_near_misses` (`symbol, bar_open_time, trigger_time, score, failed_conditions, metrics`) — **không** tạo signal/notification/paper/outcome; giữ nguyên ngưỡng `taker_buy_5m ≥ 0.65` (quyết định PRL 30/12/2026: taker 0.64 bị bỏ có chủ ý, không mở luồng riêng); retention 30 ngày.

#### P2-C. Telegram outbox (`app/services/telegram.py` + `notifications`)
- [x] **P2-C1 — Outbox worker:** `TelegramOutbox` + `SqlOutboxRepository`, expire trước khi gửi (EXPIRED/SUPPRESSED_STALE), gửi tuần tự ≤1 msg/s/chat, SENT/sent_at, 429 đọc retry_after, retry tối đa 3 lần backoff, FAILED + cập nhật signals.alert_status; test FakeRepo xanh. **Ghi chú cũ:** poll `notifications` PENDING còn hạn (`expires_at IS NULL OR now <= expires_at`), `next_attempt_at` đến hạn; gửi tuần tự ≤1 msg/s/chat; thành công → `SENT` + `sent_at`; lỗi 429 đọc `retry_after`; retry tối đa 3 lần với backoff, lưu `attempts`, `error`, `next_attempt_at`; hết lượt → `FAILED`; quá `expires_at` → `EXPIRED`, không gửi; cập nhật `signals.alert_status=SENT`/`FAILED` khi phù hợp.
- [x] **P2-C2 — Dedupe:** unique `dedupe_key` DB + template `PUMP:{signal_id}`/`TEST:{ts}`; notification tạo cùng transaction với signal trong SignalRepository; restart không gửi lại tin đã SENT; test format/outbox xanh. **Ghi chú cũ:** unique `dedupe_key`; `PUMP:{signal_id}`, `DUMP_CONFIRM:{signal_id}`; enqueue cùng transaction với signal/trade; restart không gửi trùng; nếu gửi xong crash trước update chấp nhận tối đa 1 tin trùng (ghi chú).
- [x] **P2-C3 — Format tin PUMP:** `format_pump_message` HTML parse mode, escape symbol/nội dung, đủ trường + leg + warnings + link web/Binance, ≤4096 ký tự, không tin rỗng; test xanh. **Ghi chú cũ:** HTML parse mode; escape symbol/nội dung; đủ: symbol, giá, 5m/15m/1h, KL 5m + vol_ratio, taker-buy 5m, score, mcap, qv24, funding, basis, cảnh báo, link web (dùng `PUBLIC_BASE_URL`) và Binance; ≤4096 ký tự; test không gửi tin rỗng.
- [x] **P2-C4 — Các loại khác (khung sẵn):** enum Notification hỗ trợ PUMP/DUMP_CONFIRM/PAPER/OUTCOME/DAILY/TEST; toggle TG_* sẵn; outbox generic mọi kind; `POST /api/telegram/test` enqueue TEST (202/400/503); format test message; test client mock xanh. **Ghi chú cũ:** `DUMP_CONFIRM` (sẽ nối ở P3), `PAPER`, `OUTCOME`, `DAILY` (07:05 VN), `TEST`; toggle `TG_NOTIFY_*`; `/api/telegram/test` gửi tin test.
- [x] **P2-C5 — Backlog priority:** `SqlOutboxRepository.fetch_due` order theo score signal giảm dần rồi created_at/id; chỉ trong backlog, không hồi tố tương lai; test FakeRepo xanh. **Ghi chú cũ:** nếu nhiều tin chờ, chọn tin còn hạn theo score giảm dần (chỉ trong backlog, không hồi tố signal tương lai).

#### P2-D. Web realtime & API nền
- [x] **P2-D1 — `/api/live`:** `build_live_items`/`build_live_payload` trả đủ fields chg1m/5m/15m/1h, qv5m, volRatio5m, takerBuy5m, score, state (COLD/WARM/HOT, PUMP vừa báo, DÀI >120, ARMED/OPEN, cảnh báo funding âm/discount), mcap, funding, basis, legDurationMin, legGainPct; test xanh. **Ghi chú cũ:** snapshot universe từ RAM/DB: `{symbol, price, chg1m, chg5m, chg15m, chg1h, qv5m, volRatio5m, takerBuy5m, score, state, mcap, funding, basis, legDurationMin, legGainPct}`; block state gồm `COLD/WARM/HOT`, `PUMP vừa báo`, `DÀI (>120') — không alert`, `ARMED`, `OPEN (A/B)`, cảnh báo discount/funding âm.
- [x] **P2-D2 — WS nội bộ `/ws/live` (hoặc SSE `/api/stream`):** `LiveBroadcaster` + `/ws/live` (auth Basic header hoặc query auth), snapshot mỗi 1s, event `signal` đẩy ngay khi signal tạo, client chậm drop frame cũ (queue max 1); test broadcaster/auth xanh. **Ghi chú cũ:** gom dữ liệu mỗi 1s; event `signal` đẩy ngay khi có signal; client chậm → gửi snapshot mới nhất (drop frame cũ); browser không gọi Binance.
- [x] **P2-D3 — Dashboard `/`:** template dashboard responsive, bảng realtime đủ cột, filter tabs, modal Lightweight Charts 1m/5m + marker signal + link Binance + card signal/paper/external placeholder; vendor `lightweight-charts.standalone.production.js` thật 163KB; JS chỉ gọi backend /api/*, /ws/live; test template/auth xanh. **Ghi chú cũ:** bảng sort/filter đủ cột theo §8.1; modal biểu đồ nến 1m/5m (Lightweight Charts vendor thật, không để file rỗng khi chạy) + marker signal + paper trade + link Binance; thanh trạng thái (giờ VN, số coin, WS, weight REST, signal hôm nay, tin chờ gửi).
- [x] **P2-D4 — Trang `/signals` + `/api/signals`, `/api/signals/{id}`:** page + API filter from/to/label/symbol, phân trang ≤200, chi tiết signal + paper_trades (P3 nối), modal chi tiết; test xanh. **Ghi chú cũ:** danh sách/filter theo ngày/nhãn/symbol, phân trang; chi tiết signal + outcome + paper sẵn khung (P3 nối dữ liệu).
- [x] **P2-D5 — `/api/klines`:** nến 1m từ DB, 5m tổng hợp đúng OHLCV/volume từ 1m, before/limit, chỉ dữ liệu DB; test aggregate_5m xanh. **Ghi chú cũ:** trả nến 1m/5m (5m tổng hợp từ 1m), phân trang `before/limit`; chỉ dữ liệu DB (không gọi Binance từ browser).

### Checklist test
- [x] `test_indicators.py`: số tay cho chg/median/vol_ratio/taker/score; clamp score 0–100; `base_qv_1m=0`/`qv_5m=0` không chia 0 và không đủ điều kiện; median loại đúng 5 nến gần nhất.
- [x] `test_leg.py`: cửa sổ 240 gồm nến t; duration tính từ trigger close = +1 phút cho nến t; coin sideway 12h rồi +6%/5m → leg ngắn pass; coin grind +1%/10m suốt 4h + nến +4%/5m → `leg_duration_min>120` bị loại; leg 23' pass (không có cận dưới 30'); broadcast 4h có nghỉ 2h → chỉ báo lại khi cooldown + leg mới thỏa; `leg_start_at == last_signal_time` được phép, `<` bị chặn.
- [x] `test_signals.py`: đủ/thiếu từng điều kiện; leg >120 không signal; cooldown tính giữa `trigger_time` (không phụ thuộc `now`); unique `(symbol, trigger_time)`; cap 20/giờ theo thứ tự thời gian chỉ chặn alert, vẫn lưu signal; `alert_status` đúng; nến lỡ > `SIG_MAX_LATENCY_SEC` không tạo signal; backfill không tạo signal; **ca PRL `taker=0.64` không tạo signal/alert/paper, ghi near-miss đúng `failed_conditions`, không nới ngưỡng 0.65**.
- [x] `test_telegram_format.py`: escape HTML, ≤4096 ký tự, đủ trường, không tin rỗng; status transitions; `dedupe_key` unique; tin quá `expires_at` → `EXPIRED`; retry 429 đọc `retry_after`; cap không hồi tố.
- [x] Integration (TestClient/FakeRepo + live Playwright; chưa test kill -9 outbox real Telegram): signal test → tạo đúng 1 row `signals` + 1 row `notifications`; kill/restart worker không gửi trùng; `/api/live` và `/ws/live` cập nhật; dashboard mở được trên điện thoại (responsive).
- [ ] **Fixture smoke 5 cú** (COLLECT/ID/RECALL/HANA) — *chưa chạy được trong phiên 30/12: cửa sổ nến thật fetch qua gateway không khớp điều kiện pump; các luật đã có unit test synthetic; cần lưu snapshot fixture rồi chạy lại*: nạp nến 1m thật vào DB test; **không hard-code giờ đẩy 09:30/16:45/17:30/22:00 là giờ signal**; xác nhận `trigger_time` (close time) nằm sau giờ bắt đầu đẩy và trong cửa sổ luật; leg các cú ~23–77' ≤120; **ca âm HANA 19/12** (bơm 15:00→19:30) các nhịp sau 2h bị chặn `DÀI`; không có nhãn XA cho xả 20:30 ngoài cửa sổ (phần outcome test ở P3).
- [x] Kiểm tra web không gọi trực tiếp `fapi.binance.com`/`fstream` (devtools/network hoặc grep code).

### Kết quả bàn giao
- Indicators + signal engine + flags/score hoàn chỉnh; Telegram outbox gửi đúng, dedupe/TTL/cap; `/api/live`, `/ws/live`, Dashboard, Signals page chạy với dữ liệu thật/mock; fixture smoke P2 đạt.

### Ghi chú
- **Kết quả P2 ngày 30/12/2026:** `pytest -q` → **126 passed, 1 skipped** (skip MySQL integration do chưa đặt TEST_DATABASE_URL); `compileall app` OK; Docker app+mysql healthy. Playwright (Chromium headless) test live: dashboard 331 coin render, WS OK, modal Lightweight Charts 1m/5m canvas vẽ được, signals page + modal chi tiết + `/signals` auth OK, mobile viewport 390px OK, console error **0**; đã sửa lỗi FE phát hiện qua Playwright (`RADAR_PAGE` set sau app.js làm trang `/signals` không init; token WS thay Basic base64 trong query; healthz 503 vẫn hiển thị trạng thái blocked; marker chart lùi 1 nến; taker null hiển thị `-`; race modal; link `?symbol=` mở modal; load today đủ trang).
- **Rà soát độc lập multi-agent (Hy4.1 Flash + GLM-5.3 Flash):** đã sửa lỗi thật: lộ Basic credential trong HTML/query/log (dùng WS token HMAC ngắn hạn + `--no-access-log` + redact `?token=`/`?auth=`); dùng đúng `SIG_LEG_LOOKBACK_MIN`/`SIG_LEG_BASE_BAND_PCT`/`SIG_REQUIRE_NEW_LEG`; tin PUMP có `#signal_id` sau khi insert; near-miss không ghi nhiễu do cooldown/new_leg; dedupe `TEST:{ts}:{rand}`; live loop chỉ build khi có client WS; thêm test token/route validation.
- **P2-E:** FE thật đã test bằng Playwright (desktop + mobile), không có lỗi console; fixture 5 cú real chưa chạy xong trong phiên (ghi rõ ở checklist), không đổi ngưỡng luật.
- Không đổi ngưỡng signal trong lúc test fixture để “cho ra signal đẹp”; fixture chỉ để xác nhận luật.
- Nến đang chạy có thể hiển thị ở UI nhưng tuyệt đối không tính chỉ báo tín hiệu.
- Nếu thêm nguồn BAPI/WS khác (cho phần lõi), cập nhật kế hoạch trước. Enrichment ngoài §16 (P6) không ảnh hưởng alert/paper/outcome.
- **Quyết định 30/12/2026 (PRLUSDT):** PRL có `taker_buy_5m=0.64 < 0.65` nên không alert; giữ nguyên ngưỡng, **không mở luồng riêng**, chạy đủ mẫu rồi mới cân nhắc nới dần nếu cần; `signal_near_misses` chỉ để có dữ liệu đánh giá sau.

---

## P3 — Outcome, Paper A/B, Stats, Settings, My Account (tùy chọn)

### Mục tiêu
Đo outcome đúng 120' từ tín hiệu (không look-ahead), mô phỏng paper A/B trung thực sau phí/slippage/funding, thống kê đủ KPI/định nghĩa mẫu số, cấu hình hot-reload, trang Settings/Stats/Paper hoạt động; module My Account tùy chọn tách biệt, an toàn.

### Giải thích
P3 quyết định chất lượng bằng chứng của toàn hệ thống. Mọi quy tắc thời gian/giá/funding phải khớp kế hoạch §6–§9. Không được “làm đẹp” kết quả bằng cách bỏ EXPIRED khỏi báo cáo, tính look-ahead, trừ trùng slippage hoặc dùng nến tín hiệu làm outcome.

### Yêu cầu cụ thể

#### P3-A. Outcome (`app/services/outcomes.py`)
- [x] **P3-A1 — Cửa sổ:** `evaluate_outcome` chỉ lấy nến open_time trong `[trigger_time, trigger_time+120')` (t+1..t+120), bỏ nến trigger; test wick nến trigger không tạo đỉnh/đáy xanh. **Ghi chú cũ:** chỉ các nến `t+1..t+120` (close_time trong `(trigger_time, trigger_time+120']`); không bao giờ dùng high/low nến tín hiệu; `trigger_price=close[t]`.
- [x] **P3-A2 — Peak/trough:** peak max high chọn nến đầu; trough chỉ low nến SAU nến đỉnh; peak ở nến cuối → trough NULL, max_dd=0, dump_duration NULL; test xanh. **Ghi chú cũ:** `peak_price=max(high[t+1..t+120])`; `peak_at=close_time` nến đạt max sớm nhất; `trough_price=min(low[peak_bar+1..t+120])`, `trough_at` nến đạt min sớm nhất; **không lấy low cùng nến đỉnh**; peak ở nến cuối `t+120` → `trough=NULL`, `max_dd=0`, `dump_duration=NULL`.
- [x] **P3-A3 — Metrics:** đủ `max_up_pct/peak_pct`, `max_dd_from_peak_pct`, `trough_vs_trigger_pct`, `time_to_peak/trough_min`, `pump_duration_min`, `dump_duration_min`, returns `+5/15/30/60/120m` từ close đúng nến; test số tay xanh. **Ghi chú cũ:** `max_up_pct`, `max_dd_from_peak_pct`, `trough_vs_trigger_pct`, `time_to_peak_min`, `time_to_trough_min`, `pump_duration_min`, `dump_duration_min`, `ret_5m/15m/30m/60m/120m` = điểm phần trăm; returns `(close[t+k]/trigger−1)*100`; funding/basis at peak nếu có snapshot.
- [x] **P3-A4 — Label:** `compute_label` inclusive 5/5/2, map XA/BAY_TIEP/VUA_LEN_VUA_XA/DI_NGANG; chỉ gắn khi DONE; test biên + 4 nhãn xanh. **Ghi chú cũ:** `did_dump = max_dd_pct ≤ −5 AND trough_vs_trigger_pct ≤ −2`; `did_up = max_up_pct ≥ +5`; map `XA/BAY_TIEP/VUA_LEN_VUA_XA/DI_NGANG`; chỉ gắn nhãn khi `DONE`.
- [x] **P3-A5 — Finalize:** DONE khi đủ 120 nến + buffer 2'; quá 240' thiếu nến → INCOMPLETE label NULL; `OutcomeService` + `SqlOutcomeRepository` cập nhật signals; test boundary xanh. **Ghi chú cũ:** chốt `DONE` khi đủ 120 nến sau trigger + buffer 2'; nếu sau 240' từ `trigger_time` vẫn thiếu nến → `INCOMPLETE`, label NULL, không kéo horizon; lưu `outcome_evaluated_at`. Nến mới của symbol cập nhật dần theo thứ tự; restart tiếp tục đúng trạng thái.
- [x] **P3-A6 — Recompute labels (tùy chọn):** `OutcomeService.recompute_labels` chỉ tính lại signal DONE từ metrics thô, không đụng INCOMPLETE; API nút sẽ nối ở P3-C. **Ghi chú cũ:** endpoint/nút chỉ tính lại label theo ngưỡng hiện tại trên các signal `DONE` (dùng metrics thô đã lưu), không phải backtest trade; không đổi outcome đã `INCOMPLETE`.

#### P3-B. Paper engine (`app/services/paper.py`)
- [x] **P3-B1 — Khởi tạo A:** `create_a_trade` entry_ref=trigger_price, entry=ref×(1−slip), stop=high_5m×1.01, TP=entry×0.95, opened=trigger_time, expires=min(+60',+120'); cap `PAPER_MAX_OPEN_PER_STRATEGY` mặc định 0 luôn tạo; test entry/PnL xanh. **Ghi chú cũ:** mỗi signal tạo trade A (nếu cap max open cho phép; mặc định `PAPER_MAX_OPEN_PER_STRATEGY=0` → luôn tạo): `entry_ref=trigger_price`, `entry_price=entry_ref*(1−slip)`, `opened_at=trigger_time`, stop=`high_5m×1.01`, TP=`entry_price×0.95`, `expires_at=min(opened_at+60', trigger_time+120')`.
- [x] **P3-B2 — Khởi tạo B ARMED:** `create_b_trade` ARMED, armed_until=trigger+90', peak_ref=high[t]; `process_b_bar` chỉ xét k≥t+1, cập nhật peak_ref=max(high[k]) trước confirm, điều kiện close/peak−1≤−2% và taker_buy_3m≤0.45, entry close[k], stop peak_ref×1.005, TP entry×0.95, expires=min(opened+60',trigger+120'); test xác nhận phút 80 + hard timeout 120 xanh. **Ghi chú cũ:** mỗi signal tạo B `ARMED`, `armed_until=trigger_time+90'`, `peak_ref_price=high[t]` (high nến tín hiệu, đã biết tại close); chỉ xét nến `k≥t+1`; cập nhật `peak_ref=max(peak_ref, high[k])` mỗi nến đóng; xác nhận khi `close[k]/peak_ref−1 ≤ −0.02` và `taker_buy_3m[k] ≤ 0.45`; entry `entry_ref=close[k]`, `opened_at=close_time[k]`, stop=`peak_ref×1.005`, TP=`entry_price×0.95`, `expires_at=min(opened_at+60', trigger_time+120')`.
- [x] **P3-B3 — B expiry & missed:** quá 90' không confirm → EXPIRED/NO_CONFIRM; confirm bar lỡ > `B_CONFIRM_MAX_LAG_SEC=30` → EXPIRED/MISSED_DATA không retro-entry; gửi DUMP_CONFIRM dedupe `DUMP_CONFIRM:{signal_id}` khi bật toggle (formatter HTML); test xanh. **Ghi chú cũ:** hết 90' chưa xác nhận → `EXPIRED` (`NO_CONFIRM`); nến xác nhận bị lỡ quá `B_CONFIRM_MAX_LAG_SEC=30` (downtime) → `EXPIRED` (`MISSED_DATA`), không retro-entry; gửi `DUMP_CONFIRM` qua outbox khi xác nhận (nếu toggle bật, dedupe `DUMP_CONFIRM:{signal_id}`).
- [x] **P3-B4 — Fill/exit engine:** `process_open_bar` xét nến sau entry: gap open→SL/TP tại open; cùng nến cả hai→SL trước; còn lại SL/TP tại mức; nến close_time==expires_at chưa chạm→TIME tại close; bỏ nến sau expiry; thiếu nến expiry + có nến sau → CANCELLED/MISSED_DATA; test gap/SL-first/TIME/no OPEN sau 120 xanh. **Ghi chú cũ:** xét nến sau nến entry theo thứ tự: (1) gap open (`open≥stop` → SL tại open; `open≤TP` → TP tại open); (2) không gap: cả stop & TP trong nến → SL trước; còn lại chạm stop/TP khớp mức đó; (3) nến `close_time==expires_at` chưa chạm → TIME tại close; `exit_price=exit_ref*(1+slip)`; chỉ xét nến sau entry; không giữ sau `trigger_time+120'`.
- [x] **P3-B5 — Phí/funding/PnL:** đủ công thức qty/fees/funding/gross/fee_pct/funding_pct/net/pnl_usd; `generate_settlement_times` theo T+k×interval 1h/4h/8h (fallback 8h chuẩn Binance), settlement trong (opened_at,closed_at], quote cuối ≤t_f, dương=short nhận; lưu funding_events; slippage_usd audit, không trừ lần 2; test số tay + funding sign xanh. **Ghi chú cũ:** `qty=notional/entry_price`; `fees_usd=notional*fee_rate*(1+exit_price/entry_price)`; funding theo `T` + `fundingIntervalHours`: với mỗi settlement `t_f ∈ (opened_at, closed_at]`, `funding_usd += qty×mark(t_f)×rate(t_f)` (dương = short nhận, âm = trả), lưu `funding_events`; `pnl_pct_gross=(entry_price−exit_price)/entry_price×100`; `fee_pct=fees_usd/notional×100`; `funding_pct=funding_usd/notional×100`; `pnl_pct_net=gross−fee_pct+funding_pct`; `pnl_usd=notional*net/100`; `slippage_usd` chỉ audit; không trừ slippage lần 2.
- [x] **P3-B6 — MFE/MAE & sensitivity:** MFE/MAE clamp ≥0 từ entry_price hiệu dụng trên nến giữ; lưu entry_ref/exit_ref; `compute_slippage_sensitivity` xấp xỉ từ ref 0.10/0.25/0.50% (đánh dấu approximate, giữ TP/SL gốc, không chạy lại state machine); test xanh. **Ghi chú cũ:** MFE/MAE clamp ≥0 từ entry_price hiệu dụng trên nến trong thời gian giữ; lưu `entry_ref_price`/`exit_ref_price`; bảng độ nhạy 0.10/0.25/0.50% tính xấp xỉ từ ref prices (ghi rõ xấp xỉ, giữ chân TP/SL gốc, không chạy lại state machine).
- [x] **P3-B7 — Status/restart/cap:** state machine ARMED→OPEN→CLOSED|EXPIRED|CANCELLED; SQL repository unique (signal_id,strategy), update idempotent, replay nến thiếu từ last_processed_bar, ARMED không retro; delist → CANCELLED/EXPIRED meta; cap>0 ghi `paper_skips` riêng (migration 005 đã áp DB) + summary skipped; test duplicate/cap/restart xanh. **Ghi chú cũ:** `ARMED→OPEN→CLOSED|EXPIRED|CANCELLED`; OPEN replay nến thiếu từ `last_processed_bar` đúng thứ tự (không tạo trùng nhờ unique `(signal_id,strategy)`); trade ARMED/OPEN giữ HOT; delist → CANCELLED/meta; nếu `PAPER_MAX_OPEN_PER_STRATEGY>0` chạm cap → không tạo trade mới, ghi nhận skipped riêng để thống kê.
- [x] **P3-B8 — Tùy chọn B filter:** `PAPER_B_FILTER_RISK=false` mặc định; bật thì không mở B khi funding ≤ −0.2% hoặc basis ≤ −3% lúc xác nhận, ghi EXPIRED/RISK_FILTER + meta để so sánh; test xanh. **Ghi chú cũ:** mặc định tắt; nếu bật không mở B khi funding ≤ −0.2% hoặc basis ≤ −3% lúc xác nhận; ghi log riêng để so sánh.

#### P3-C. Stats, API & trang UI
- [x] **P3-C1 — `stats.py` + API:** `app/services/stats.py` (hàm thuần + loader) + `/api/paper`, `/api/paper/summary`, `/api/stats/breakdown?dim=hour,mcap,score,vol_ratio,taker,funding`, `/api/stats/near-misses`; KPI đủ: tổng signal, status A/B, TP/SL/TIME/EXPIRED/CANCELLED, fill rate B, win rate/avg/median/expectancy/PF/PnL/chuỗi lỗ/drawdown, MFE/MAE, so sánh A/B, bucket giờ VN/mcap/score/vol/taker/funding, độ nhạy slippage; test_stats.py xanh. **Ghi chú cũ:** `/api/paper`, `/api/paper/summary`, `/api/stats/breakdown?dim=hour,mcap,score,vol_ratio,taker,funding`; KPI: tổng signal, số trade A/B, TP/SL/TIME/EXPIRED/CANCELLED, fill rate B, win rate, avg/median net, expectancy, profit factor, tổng PnL USD, chuỗi lỗ dài nhất, drawdown equity, MFE/MAE trung bình, so sánh A/B, bucket market cap (1–10M, 10–50M, 50–200M, 200–500M), giờ VN, score, vol, taker, funding/basis, chg_5m, độ nhạy slippage.
- [x] **P3-C2 — Định nghĩa mẫu số:** metrics chỉ trên CLOSED; EXPIRED/CANCELLED không vào win rate; fill rate B = (OPEN+CLOSED)/tổng signal; expectancy theo signal B (chưa vào=0); skipped báo cáo riêng từ `paper_skips`; INCOMPLETE loại khỏi tỷ lệ nhãn; test xanh. **Ghi chú cũ:** win rate/expectancy/PF/DD chỉ trên trade **CLOSED**; EXPIRED/CANCELLED không tính vào win rate; báo cáo riêng B fill rate, expectancy theo signal (B không vào = 0), số skipped; `INCOMPLETE` loại khỏi tỷ lệ nhãn.
- [x] **P3-C3 — Trang `/paper`:** template paper.html + JS tabs/filter strategy/status/symbol, thẻ tổng quan, bảng trade đủ ref/effective/stop/TP/exit/PnL gross-net/PnL$/fees/funding/MFE-MAE/opened/closed; Playwright live seed 2 trade render đúng, 0 console error. **Ghi chú cũ:** tab A/B hoặc cột strategy; thẻ tổng quan; bảng ARMED/OPEN/CLOSED/EXPIRED/CANCELLED; exit reason, PnL gross/net, ref/effective prices, MFE/MAE; filter.
- [x] **P3-C4 — Trang `/stats`:** thẻ KPI, bar phân bố nhãn CSS, bảng breakdown theo dim (chọn hour/mcap/score/vol_ratio/taker/funding), bảng so sánh A/B + độ nhạy slippage, near-miss, nút "Tính lại nhãn" gọi `POST /api/outcomes/recompute-labels`; Playwright live OK. **Ghi chú cũ:** bảng GROUP BY + biểu đồ cột CSS/SVG; phân bố nhãn; win rate/avg net theo bucket; A vs B; độ nhạy slippage; nút "Tính lại nhãn" (nếu làm) chỉ phân loại lại.
- [x] **P3-C5 — Trang `/settings` + API GET/PUT `/api/settings`:** form 73 field từ metadata (type/min/max/pattern), validate Pydantic + range + cross-field, chặn key lạ/immutable (`OUTCOME_HORIZON_MIN`, `PAPER_HARD_TIMEOUT_FROM_SIGNAL_MIN`), lưu `app_settings` updated_at, log, hot-reload ngay qua SettingsManager + loop 10s; hiển thị health/weight prod/reserve/adhoc/blocked_until/ramp_until/ban_count; nút Telegram test; test Playwright lưu thử 21→áp dụng OK (đã dọn override). **Ghi chú cũ:** form sửa ngưỡng hợp lệ (validate range), lưu `app_settings`, hot-reload 10s; hiển thị health/rate-limit (weight production/reserve/ad-hoc, **`api_state.blocked_until`/`ramp_until`/`ban_count`**); nút Telegram test; không cho sửa hằng số `OUTCOME_HORIZON_MIN`; mọi thay đổi ghi log/updated_at.
- [x] **P3-C6 — Signals page hoàn chỉnh:** bảng thêm cột Cảnh báo (funding âm/extended/mcap?), filter ngày/nhãn/symbol, modal chi tiết có peak/trough + thời gian, returns 5/15/30/60/120m, flags, paper trades đầy đủ exit/ref/effective/gross/net/PnL/MFE-MAE/fees/funding, khung tab Phân tích đa sàn placeholder P6; Playwright OK. Bổ sung 30/12/2026: chart modal hỗ trợ nến 1m/5m/15m, trục giờ VN (+7h), hiển thị giá live WS, tự refresh 5s khi mở, ưu tiên hiển thị PUMP vừa báo · ARMED/OPEN khi vừa có signal và đang có trade paper. Tối ưu FE 30/12/2026: refresh định kỳ cập nhật chart in-place (setData), chỉ tạo lại chart khi đổi symbol/khung, giữ nguyên vùng zoom/scroll, chỉ redraw khi nến đóng mới thay đổi (không nhấp nháy/giật). **Ghi chú cũ:** hiển thị outcome/labels/returns/max up/max DD/cảnh báo + paper liên quan; filter ngày/nhãn/symbol; chi tiết signal; khung tab “Phân tích đa sàn” (P6 nối dữ liệu; chưa có thì hiện “chưa đủ dữ liệu”).
- [x] **P3-C7 — Daily digest (nếu bật):** `app/services/digest.py`: tổng hợp ngày VN hôm qua (số signal, tỷ lệ nhãn DONE, PnL/fill A/B, top 3 coin), escape HTML, ≤4096, không gửi rỗng, toggle `TG_DAILY_DIGEST`, giờ `TG_DAILY_AT_VN=07:05`, dedupe `DAILY:{YYYY-MM-DD}`, loop 30s; enqueue test fake repo xanh (đã nối task nền `daily_digest`/`account_sync` trong `app/main.py` ở P3-E). **Ghi chú cũ:** 07:05 VN gửi tổng hợp số signal, tỷ lệ nhãn, PnL A/B, top 3 coin; không gửi tin rỗng; `dedupe_key=DAILY:{YYYY-MM-DD}`.
- [x] **P3-C8 — Near-miss stats (v1.2):** `GET /api/stats/near-misses` + `near_miss_stats` đếm total và by_condition từ `signal_near_misses`, hiển thị trang Stats, không đưa vào alert/paper/win rate; test xanh. **Ghi chú cũ:** query đơn giản đếm `signal_near_misses` theo `failed_conditions` để đánh giá ngưỡng sau 3–4 tuần; không đưa vào alert/paper/win rate.

#### P3-D. My Account (tùy chọn, tắt mặc định)
- [x] **P3-D1 — Guard & client:** `app/services/account.py`: `ENABLE_PRIVATE_ACCOUNT=false` mặc định; `validate_account_request` chỉ cho GET đúng allowlist `{/fapi/v3/balance,/fapi/v3/positionRisk,/fapi/v1/openOrders,/fapi/v1/userTrades}`, chặn mọi POST/PUT/DELETE + path ngoài allowlist trước khi gọi HTTP/limiter; `ReadOnlyAccountClient` ký HMAC SHA256, header X-MBX-APIKEY, đi qua cùng RateLimiter bucket `reserve`, không log/không trả key-signature trong lỗi; test xanh. **Ghi chú cũ:** `ENABLE_PRIVATE_ACCOUNT=false` mặc định; chỉ khi bật + có key read-only; HTTP client riêng allowlist endpoint GET tài khoản; chặn mọi POST/PUT/DELETE và endpoint ngoài allowlist; request qua cùng RateLimiter + reserve; không log key/signature.
- [x] **P3-D2 — Sync & UI:** `AccountService.sync_once` lấy balance/positions/openOrders + userTrades cho symbol có vị thế/lệnh, chuẩn hóa + lưu `my_trades` idempotent; `run()` lặp mỗi `PRIVATE_API_POLL_SEC=20`s, `get_summary()` tự sync khi mở trang nếu stale; trang `/account` + `/api/account/summary`, `/api/account/trades` (filter symbol/from/to/page), ẩn nav + 404 khi tắt/thiếu key; không dùng cho signal/paper; test normalize/service/routes xanh (task nền nối main ở P3-E). **Ghi chú cũ:** `account_sync` mỗi `PRIVATE_API_POLL_SEC=20`s (hoặc khi mở trang) lấy số dư, vị thế, lệnh mở, fill; lưu `my_trades`; trang `/account` + `/api/account/summary`, `/api/account/trades`; ẩn khi không bật; không dùng cho tín hiệu/paper.
- [x] **P3-D3 — Test guard:** `test_account_guard.py` (6 tests) chặn POST/DELETE/PUT/endpoint lạ, không HTTP khi bị chặn hoặc module tắt; verify HMAC + reserve bucket + lease release; 429 lỗi an toàn không lộ secret; không gọi Binance thật. **Ghi chú cũ:** `test_account_guard.py` chặn POST/DELETE/endpoint lạ; không gọi Binance thật trong unit test.

### Checklist test
- [x] `test_outcomes.py`: high/low nến kích hoạt **không** được tính (wick trước tín hiệu không tạo did_up); chỉ dùng close[t+k] cho returns; đỉnh rồi đáy sau đỉnh; low cùng nến đỉnh không tính trough; đỉnh ở nến cuối → max_dd=0, không XA giả; thiếu dữ liệu → PENDING; quá 240' vẫn thiếu → INCOMPLETE; xả sau 120' → không phải XA (BAY_TIEP/DI_NGANG tùy); tính đúng `dump_duration_min`, `time_to_peak_min`, `pump_duration_min`; biên đúng inclusive 5%/2%.
- [x] `test_paper.py`: entry/exit hiệu dụng = ref ± slip; PnL net không trừ slippage 2 lần (case tay $100, phí 0.05%, slip 0.10%); funding sign (rate dương short nhận, âm short trả) và lịch 1h/4h/8h + T; đổi slip 0.25% recompute đúng từ ref; cùng nến chạm SL & TP → SL; gap vượt SL khớp open; gap dưới TP khớp open; A timeout close `t+60`; B xác nhận phút 80 → hard timeout `trigger_time+120'` (còn 40'); B arm quá 90' → EXPIRED; không trade nào giữ sau `trigger_time+120'`; B lỡ nến xác nhận quá `B_CONFIRM_MAX_LAG_SEC` → EXPIRED/MISSED_DATA, không retro-entry; B không dùng high/low tương lai; unique `(signal_id,strategy)`; cap max open báo skipped; MFE/MAE clamp ≥0.
- [ ] `test_account_guard.py`: chặn POST/DELETE/endpoint ngoài allowlist; request account qua cùng limiter (nếu bật).
- [x] Stats tests (`test_stats.py` 10 tests): EXPIRED không vào win rate; B fill rate đúng; INCOMPLETE loại khỏi tỷ lệ nhãn; PnL tổng/lý do thoát đúng; `GET/PUT /api/settings` validate range, hot-reload; `OUTCOME_HORIZON_MIN` không sửa được.
- [ ] Fixture smoke P3: 5 cú COLLECT/ID/RECALL/HANA → A/B tạo trade, kết quả hợp lý (TP −5% hoặc SL/timeout), không giữ quá 120' từ trigger; outcome phần lớn XA/VUA_LEN_VUA_XA, mọi XA có dump trong cửa sổ; **ca âm HANA 19/12** không có XA cho xả 20:30 ngoài 120'; **ca âm 1000PEPE** mcap không sai hệ số. — *Chưa đạt trong phiên 30/12: probe nến thật Binance đúng cửa sổ UTC cho COLLECT 26/12 02:30Z, ID 26/12 10:30Z, RECALL 25/12 15:00Z, HANA 26/12 10:30Z đều 0 tín hiệu strict (chỉ near-miss 10/13/13/3, taker 5m không đạt 0.65 cùng lúc), nên không thể tạo trade thật từ 5 cú này; đã kiểm real 1000BONK mcap 176.9M nguồn spot (không sai 1000×), 1000000MOG 19.6M; 1000PEPE không có trong universe hiện tại. Không nới ngưỡng để ép fixture.*
- [ ] Integration: kill app giữa chừng có signal/OPEN/ARMED → restart không trùng alert/trade, OPEN replay đúng, ARMED không retro-entry, outcome tiếp tục; rút mạng 2 phút → WS/kline hồi, trade OPEN reconcile đúng. — *Đã test thật MySQL+Docker 30/12: seed ZTESTUSDT (signal PENDING + 125 nến) và ZTEST2USDT (signal INCOMPLETE + paper A OPEN đã xử lý tới t+2); `docker compose kill app` rồi start lại: outcome ZTESTUSDT chuyển DONE/VUA_LEN_VUA_XA; A_ZTESTUSDT đóng TP đúng; A_ZTEST2USDT replay nến thiếu đóng TP; B cả hai EXPIRED không retro-entry; 4 trade / 4 cặp (signal_id,strategy) duy nhất, restart lần 2 không đổi trạng thái, log 0 ERROR/WARNING. Riêng kịch bản rút mạng 2 phút + WS/kline hồi chưa mô phỏng trong phiên (để P4 soak).*
- [x] Đối chiếu tay ít nhất 3 trade mẫu (gồm 1 case qua funding, 1 case gap SL/TP) khớp PnL/outcome từng con số. — *3 mẫu: (1) DB integration ZTESTUSDT A TP: entry_ref=100, entry=99.9, exit_ref=94.905, exit=94.9999, fees=0.09755, gross=4.905%, net=4.8075%, PnL=$4.8075, MFE/MAE=5.906/1.101; (2) DB integration ZTEST2USDT A replay: entry_ref=200→entry=199.8, exit_ref=189.81→exit=189.9998, fees=0.09755, gross=4.905%, net=4.8075%; (3) funding case (unit test numeric): entry=99.9, exit_ref=95→exit=95.095, qty=1.001001, gross=4.80981%, fees=0.097595, funding +0.100100 (rate +0.001, mark 100, short nhận), net=4.812315%, PnL=$4.812315; gap SL case: stop=103.02, open gap=105.02→exit=105.12502, gross=-5.23025%, fees=0.102615, net=-5.332865%. Khớp công thức test_paper/test_outcomes.*

### Kết quả bàn giao
- Outcome engine + paper A/B + stats/API + các trang Signals/Paper/Stats/Settings hoàn chỉnh; My Account tùy chọn hoạt động/ẩn đúng; unit/integration/fixture đạt; checklist test có bằng chứng.

### Ghi chú
- **Kết quả P3 ngày 30/12/2026:** `pytest -q` → **171 passed, 1 skipped** (skip MySQL integration do chưa đặt TEST_DATABASE_URL); `compileall app` OK; `docker compose up -d --build` app+mysql healthy, healthz 200. Playwright Chromium headless live (desktop 1440 + mobile 390): dashboard realtime charts, Signals + modal chi tiết returns/outcome/paper, Paper tabs/cards/table, Stats cards/bars/breakdown/compare/slippage/near-miss, Settings 73 field + health + save/revert qua CSRF header, Account nav ẩn khi tắt — **0 console error**.
- **Rà soát độc lập multi-agent (Hy4.1 Flash + GLM-5.3 Flash) và đã sửa:** (1) `ReadOnlyAccountClient` trước đây đi tắt `api_state`: nay preflight đọc `api_state` (đang ban → không gọi HTTP/limiter; DB lỗi → fail-closed), 429/418 ghi block dùng chung qua `compute_block_state`, cập nhật server weight header, vẫn bucket `reserve`; (2) funding quotes trước đây chỉ RAM: thêm bảng `funding_quotes` (migration `sql/006_funding_quotes.sql`, đã áp DB), engine flush/merge quote theo symbol để restart replay funding đúng, settlement thiếu quote được đánh dấu `missing` + `meta.funding_incomplete` thay vì im lặng =0; (3) outcome chốt `INCOMPLETE` sau 240' kể cả dữ liệu bù muộn, không cho biến thành DONE sau deadline; (4) khôi phục encoding UTF-8 `.env.example`/`.env` (chỉ thêm 2 dòng `PAPER_B_FILTER_RISK`); (5) lọc `symbol` áp cả near-miss; (6) WS token HMAC 5' hết hạn làm UI mất realtime: thêm `GET /api/ws-token` cấp token mới khi reconnect + refresh định kỳ 4'; (7) `apiJson` đọc `detail/errors` khi lỗi, Settings bỏ ô số trống, status bar hiện DEGRADED/rate-state lỗi, refresh Signals hôm nay định kỳ; (8) thêm header `X-Radar-Request: web` cho POST/PUT/PATCH/DELETE `/api/*` (chống CSRF với Basic auth), JS tự gửi.
- **Wiring main:** task nền mới `outcome_evaluator` (10s), `paper_engine` (5s, có mark_store + funding_info), `daily_digest` (30s), `account_sync` (chỉ khi `ENABLE_PRIVATE_ACCOUNT=true` + key read-only, tắt mặc định) và callback signal/live giữ nguyên; shutdown đóng account client sạch. Poller đã sẵn ưu tiên HOT cho trade ARMED/OPEN và outcome PENDING.
- **Giới hạn ghi rõ:** fixture smoke 5 cú real chưa có tín hiệu strict từ dữ liệu Binance lấy được (không nới ngưỡng); rút mạng 2 phút/WS reconnect chưa soak (P4); migration P6 external đổi thành `sql/007_external_context.sql` do 005/006 đã dùng.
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
- [ ] **P4-01 — Test lỗi/edge:** mock WS bơm message lỗi/thiếu field/rác → parser sống; REST 5xx/timeout/429/418 → backoff đúng, không loop; **418 (có/không retry-after) ghi `api_state`, mọi task/script dừng tới hết hạn, không gọi `/time`, sau ban ramp 50%/10'**; BAPI lỗi/429/timeout → cache cũ, alert không bị chặn; DB restart giữa chừng → reconnect / fail-closed rate limit.
- [ ] **P4-02 — Restart & network:** kill -9 app giữa phiên có signal/OPEN/ARMED → khởi động lại không trùng alert/trade, trạng thái đúng, không retro-entry; rút mạng 2 phút rồi khôi phục → WS/kline tự hồi, trade OPEN replay đúng, signal/B quá lag không tạo hồi tố; **restart khi đang bị ban vẫn không gửi REST sớm (đọc `api_state`)**.
- [ ] **P4-03 — Rate limit thực tế:** log 24h/72h không 429/418; weight header thực tế nằm trong ngân sách 1100 = 700+100+300; reserve 100 còn nguyên cho retry/reconcile (không bị poll/ad-hoc ăn); scheduler giảm tải đúng khi nhiều WARM/HOT; ad-hoc tự dừng khi production+reserve >770; `tools/scan.py` không chạy song song/vượt 300/phút; ARMED/OPEN không bị hạ tầng; `api_state`/`ramp_until` hiển thị đúng.
- [ ] **P4-04 — Hiệu năng/tài nguyên:** chạy 48–72h với dữ liệu Binance thật; `docker stats`: RAM app < 500MB–1GB, CPU ổn định; không vượt đĩa; log không phình; latency `trigger_time` (close nến) → `detected_at` → `notifications.sent_at`: p95 ≤ 20s với HOT/WARM, ≤ 90s với COLD.
- [ ] **P4-05 — Backup/restore:** cron backup hằng ngày (các bảng bắt buộc); test restore ít nhất 1 lần vào DB mới; xác nhận dữ liệu signals/paper/symbols/app_settings khôi phục đủ; script không lộ mật khẩu trong `ps`/log.
- [ ] **P4-06 — Bảo mật:** kiểm tra Basic auth toàn bộ route trừ `/api/healthz`; MySQL không publish; firewall/VPN/HTTPS khuyến nghị ghi README; secrets không bị log/commit; `.env` quyền 600; không có allowed endpoint giao dịch trong code/account guard.
- [ ] **P4-07 — Observability:** `/api/healthz` đủ DB/WS/poller/queue/jobs + `api_state` (blocked_until/remaining/ramp_until/ban_count), đỏ khi đang ban; `/metrics` debug (weight_prod/reserve/adhoc, blocked_remaining); JSON log có job/symbol; cảnh báo log/Telegram khi WS chết >5', queue kẹt, 429/418, cache BAPI >24h; job enrichment lỗi không làm health đỏ.
- [ ] **P4-08 — Dọn code:** không còn file rỗng ngoài dự kiến; xóa dead code/TODO không cần thiết; requirements/README cập nhật; `python -m compileall app` + full pytest xanh; `docker compose config` sạch.
- [ ] **P4-09 — Kiểm tra nghiệm thu v1:** checklist mục 12.3 bên dưới; ghi lại kết quả thực tế (số liệu 72h, ảnh/test output).

### Checklist test / nghiệm thu v1
- [ ] Web dashboard cập nhật ≤ 2 giây cho giá/funding; universe đúng tiêu chí mcap (đối chiếu tay 10 coin, có 1 coin hệ số 1000 như 1000PEPE).
- [ ] Mỗi signal hợp lệ → đúng 1 tin Telegram (mẫu đủ thông tin) trừ khi bị cap 20/giờ hoặc quá TTL (có `alert_status` rõ), không gửi coin ngoài universe/cooldown.
- [ ] Chạy liên tục tối thiểu 72h: không crash, không 429/418, không mất nến đã đóng (số nến/symbol/ngày ≈ 1440 trừ bảo trì).
- [ ] Rate-limit v1.2: ad-hoc/backfill chỉ qua Gateway; `api_state.blocked_until` chặn đúng; sau ban ≤50%/10'; không vượt 700/100/300; script song song không vượt ad-hoc 300/phút.
- [ ] Mọi con số PnL/outcome khớp tay ≥3 trade mẫu (gồm case funding + gap SL/TP); slippage không bị trừ hai lần.
- [ ] `docker compose up -d --build` từ máy sạch (có `.env`) dựng được toàn bộ hệ thống; backup/restore OK.
- [ ] Không trade OPEN/ARMED nào sống sau `trigger_time+120'`; không B-entry hồi tố sau downtime; `outcome_status` không còn PENDING quá `trigger_time+240'`.
- [ ] Không có dấu hiệu look-ahead trong outcome/paper (kiểm tra test + fixture nến trigger có wick lớn).

### Kết quả bàn giao
- Báo cáo soak 48–72h (uptime, RAM/CPU, weight/429, latency p95, số signal, lỗi); kết quả backup/restore; checklist nghiệm thu v1 đã ký; tag/commit v1.0 sẵn sàng chạy paper.

### Ghi chú
- Nếu 429/418 xảy ra: dừng tăng tải, kiểm tra weight/limiter/scheduler và `api_state` trước khi chạy lại soak; không che lỗi bằng cách tắt log/health.
- Không thêm tính năng mới ở P4 (ML cho tín hiệu, depth, multi-exchange cho tín hiệu, auto-trade…). Lớp enrichment đa sàn/AI §16 là P6 riêng, tắt được, không ảnh hưởng alert.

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
- Không đánh giá edge trên vài chục lệnh/vài ngày; không thêm ML cho tín hiệu/depth/đa sàn cho tín hiệu trước khi v1 ổn định và đủ dữ liệu. Enrichment đa sàn/AI chỉ làm ở P6 sau tín hiệu, không ảnh hưởng alert/paper/outcome.

---

## P6 — Enrichment đa sàn & AI sau tín hiệu (v1.2; sau v1 hoặc song song P4)

### Mục tiêu
Với **chỉ các coin đã đạt điều kiện/có signal Binance**, tự động lấy thêm góc nhìn tổng quan: volume chia theo sàn (CEX/DEX), thanh khoản DEX, mức tập trung, token mapping — lưu snapshot có nguồn/thời điểm; tính risk score tất định; tùy chọn AI tóm tắt rủi ro có cấu trúc. **Alert PUMP/DUMP_CONFIRM, paper A/B, outcome vẫn 100% Binance và không chờ lớp này.**

### Giải thích
Binance có thể chỉ chiếm một phần volume toàn cầu của token; nhìn thêm cơ cấu sàn giúp đánh giá rủi ro thao túng/trượt giá. Tuy nhiên dữ liệu ngoài có thể thiếu/sai/trễ và provider thay đổi chính sách, nên phải tách hoàn toàn khỏi luồng tín hiệu, có cache/fail-open, không gọi cho toàn universe. AI chỉ diễn giải trên dữ liệu đã chuẩn hóa, tắt mặc định.

### Yêu cầu cụ thể
- [ ] **P6-01 — Schema & migration:** thêm `external_asset_map`, `external_snapshot`, `signal_analysis` theo kế hoạch §9.2 (migration `sql/005_external_context.sql`); model SQLAlchemy + test roundtrip/unique `(signal_id, provider)`; backup bao gồm các bảng này.
- [ ] **P6-02 — Config & .env:** các biến AI/OpenCode Go đã được thêm vào `.env.example`/`.env`/`app/config.py` (`ENABLE_AI_ANALYSIS`, `AI_PROVIDER=opencode-go`, `AI_BASE_URL=https://opencode.ai/inference/go`, `AI_MODEL=deepseek-v4.1-flash`, `AI_API_KEY`, `AI_TIMEOUT_SEC=20`, `AI_MAX_CALLS_PER_DAY=100`, `AI_PROMPT_VERSION=v1`; `.env` local bật `ENABLE_AI_ANALYSIS=true` + key `opencode-go` hiện có, `.env.example` để trống key/false). Khi làm P6 bổ sung các biến external còn lại: `ENABLE_SIGNAL_CONTEXT=true`, `EXTERNAL_DATA_ENABLED=true`, `EXTERNAL_PROVIDER_ORDER=coinpaprika,dexscreener`, `EXTERNAL_TIMEOUT_SEC=10`, `EXTERNAL_CACHE_MIN=30`, `EXTERNAL_MAX_REQUESTS_PER_MIN=30`, `EXTERNAL_CONTEXT_RETENTION_DAYS=90`, `COINPAPRIKA_API_KEY`, `COINGECKO_API_KEY`, `DEXSCREENER_API_KEY` (placeholder), `TG_NOTIFY_ANALYSIS=false`; validate range, `.env.example` + test keys/comment khớp; secret không log/không trả browser.
- [ ] **P6-03 — `external_data.py` adapter CoinPaprika:** map `base_asset` → coin_id (ưu tiên contract/chain/tên, cache `external_asset_map`, ambiguous/unmatched → không lấy số); gọi `/v1/coins/{coin_id}/markets?quotes=USD`; normalize sàn/cặp/volume/share, gộp theo sàn; limiter riêng `EXTERNAL_MAX_REQUESTS_PER_MIN`, timeout, retry có backoff, 429 đọc `retry-after`, không scrape.
- [ ] **P6-04 — `external_data.py` adapter DexScreener:** dùng chain/contract từ Alpha/spot để tìm pair DEX; normalize pool (dex, pair, liquidity USD, volume 1h/6h/24h, price, fdv/mcap); tổng hợp `dex_liquidity_usd`, `dex_volume_24h_usd`, `dex_pool_count`; token trùng ticker/không rõ contract → unmatched.
- [ ] **P6-05 — Snapshot & risk metrics:** chỉ chạy `signal_context` cho signal mới/vừa đạt điều kiện (queue idempotent theo `(signal_id, provider)`), cache theo `base_asset` 30 phút; tính các metrics tất định (§16.5): `binance_share_pct`, `cex_share_pct`, `dex_share_pct`, `venues_count`, `top1_venue_share_pct`, `hhi`, `dex_liquidity_usd`, `turnover_ratio`, `price_divergence_pct`, `data_quality`; `missing_data` khi thiếu/stale/mismatch; **không ảnh hưởng alert/paper/outcome**.
- [ ] **P6-06 — API & UI:** `GET /api/signals/{id}/context`, `POST /api/signals/{id}/context/refresh` (rate-limited 1 lần/5 phút/signal); tab “Phân tích đa sàn” trên trang/modal signal: bảng volume theo sàn, thẻ DEX, thẻ risk (HHI/top-1/turnover/divergence), badge `stale/missing/ambiguous`, ghi rõ nguồn + `fetched_at`; dashboard/modal không gọi provider từ browser.
- [ ] **P6-07 — Risk score & AI OpenCode Go (tùy chọn; `.env` local đang bật):** `analysis_worker` chỉ đọc snapshot external + metrics Binance của signal; risk tier/score tất định lưu trước; nếu `ENABLE_AI_ANALYSIS=true`: gọi **OpenCode Go** `POST {AI_BASE_URL}/openai/v1/chat/completions` (`AI_BASE_URL=https://opencode.ai/inference/go`, `AI_MODEL=deepseek-v4.1-flash`) với header `Authorization: Bearer ${AI_API_KEY}`, `x-opencode-session: ses_pumpshort_<signal_id>` (stable), `User-Agent: pump-short-radar/1.0`; body OpenAI Chat Completions `stream=false`, `max_tokens` đủ lớn (mặc định 600), prompt có version, input JSON có cấu trúc; parse `choices[0].message.content` (bỏ qua `reasoning_content`; content rỗng/parse fail → `FAILED`), output JSON schema (`risk_level, risk_score, summary_vi, reasons, missing_data, confidence`), validate schema; timeout/fail-open (`FAILED` không ảnh hưởng alert); 401/403 → log + tạm tắt AI; 429 đọc `retry-after`/cooldown; giới hạn `AI_MAX_CALLS_PER_DAY=100`; lưu `provider/model/prompt_version/input_hash/latency/cost/status`; không gửi secret/vị thế/tài khoản; phòng prompt injection; chỉ gọi cho signal/refresh, không gọi free-tier model ngoài OpenCode. Key `opencode-go` trong `.env` đã kiểm tra 30/12/2026: `GET /v1/usage`, `GET /v1/models`, `POST /openai/v1/chat/completions` đều 200; thêm health-check nhẹ usage/models trong `/settings` hoặc job health để phát hiện key hết hạn/401.
- [ ] **P6-08 — Telegram follow-up (tùy chọn):** `TG_NOTIFY_ANALYSIS=false` mặc định; nếu bật, gửi tin follow-up sau alert PUMP (dedupe `ANALYSIS:{signal_id}`, TTL riêng), gắn nhãn “phân tích tham khảo”, không thay/không làm trễ tin PUMP.
- [ ] **P6-09 — Quan sát & lỗi:** log/metric `external_requests_total`, `external_requests_failed`, `external_context_pending`, `ai_calls_today`, `ai_failed`; provider 429/5xx/timeout → cache còn hạn/stale hoặc `missing_data`, không exception chết task; không gọi external cho coin không có signal; ToS/attribution từng provider tuân thủ; không scrape website.
- [ ] **P6-10 — Đánh giá sau này:** đối chiếu risk tier/score (và AI nếu bật) với outcome/paper sau 3–4 tuần; chưa dùng để chặn alert/đổi luật cho tới khi đủ mẫu và cập nhật kế hoạch.

### Checklist test
- [ ] `test_external_data.py`: parse fixture CoinPaprika markets → `venues[]`/share/top-1/HHI; parse fixture DexScreener → pool/liquidity; contract/chain mapping đúng, trùng ticker → ambiguous (không match bừa); provider 429/timeout → cache/stale/`missing_data`, không exception; cache theo base_asset; request count chỉ tăng khi có signal/refresh; limiter ngoài không đụng ngân sách `fapi`.
- [ ] `test_analysis.py`: risk score tất định khớp fixture; AI tắt → `SKIPPED`; gọi mock OpenCode Go đúng URL `/openai/v1/chat/completions`, header `Authorization`/`x-opencode-session`/`User-Agent`, body `model` + `stream:false`; AI timeout/JSON lỗi/401/429 → `FAILED`/cooldown, alert/paper không đổi; output đúng schema, lưu version/input_hash; không lộ secret; Telegram follow-up không làm trễ/không thay tin PUMP; `AI_MAX_CALLS_PER_DAY` chặn gọi vượt ngày; không gọi free-tier model ngoài OpenCode.
- [ ] Integration: mock provider → signal test tạo snapshot + `/api/signals/{id}/context` trả đúng; provider chết hoàn toàn → alert Binance vẫn gửi bình thường; tab UI hiển thị `missing/stale`; không có request external cho coin không signal.
- [ ] ToS/attribution: ghi nguồn trong snapshot/UI; không scrape; key trong `.env` quyền 600, log redact.

### Kết quả bàn giao
- Signal có tab “Phân tích đa sàn” với cơ cấu volume theo sàn, DEX liquidity, risk metrics tất định, nguồn/thời điểm/stale; AI brief tùy chọn tắt mặc định; alert/paper/outcome Binance không đổi; báo cáo số signal có/thiếu dữ liệu ngoài và lỗi provider.

### Ghi chú
- Không dùng dữ liệu ngoài để phát sinh/loại signal, đổi alert, đổi paper/outcome; không gọi provider cho toàn universe (chỉ signal/coin đạt điều kiện).
- Provider/plan/giới hạn có thể thay đổi (ví dụ CoinGecko tickers có thể yêu cầu gói Analyst; CMC market-pairs có thể cần gói cao hơn) — kiểm tra docs/ToS khi code; adapter cho phép thay provider.
- Token trùng ticker/không map được contract → `ambiguous/unmatched`, không bịa số liệu.
- AI chỉ là ý kiến tham khảo có cấu trúc, không phải sự thật; không dùng AI để che/làm đẹp kết quả.

---

## Phụ lục A — Ma trận test tối thiểu theo module

| File test | Phạm vi bắt buộc | Trạng thái |
|---|---|---|
| `test_config.py` (P0) | env keys/comment khớp 99 biến, validation range/cross-field, immutable (gồm AI), override, hot-reload loop | [x] |
| `test_logging.py` (P0) | JSON fields, redact key nhạy cảm + token Telegram trong URL/message | [x] |
| `test_connectivity.py` (P0) | Binance REST, WS mock server, Telegram getMe/getChat, skip/error, không lộ token, cache/health summary | [x] |
| `test_auth_health.py` (P0) | healthz public/503, basic auth 401/200, connectivity endpoint, metrics | [x] |
| `test_models_schema.py` (P0) | 11 bảng SQL ↔ SQLAlchemy models khớp cột, key columns | [x] |
| `test_db_integration.py` (P0, optional MySQL) | MySQL thật: bảng, AppSetting JSON, reload override, immutable, pending count | [x] (chạy với MySQL tạm) |
| `test_db.py` (P0) | `wait_ready()` retry/backoff, không sleep thừa sau lần thử cuối | [x] |
| `test_indicators.py` | công thức, units, median loại 5 nến, guard chia 0, score clamp | [ ] |
| `test_universe.py` | underlyingType COIN, multiplier, nguồn giá/mcap, hysteresis, CORE/UNKNOWN_WATCH | [ ] |
| `test_token_info.py` | Alpha/spot parse, duplicate chain, offline/fullyDelisted, cache payload/lỗi | [ ] |
| `test_leg.py` | 240 nến gồm t, duration close-time, grind loại, leg ngắn pass, new-leg >= | [ ] |
| `test_signals.py` | điều kiện, cooldown trigger_time, latency, unique, cap FIFO, flags, score | [ ] |
| `test_outcomes.py` | loại nến trigger, peak/trough sau đỉnh, returns, label, INCOMPLETE, biên | [ ] |
| `test_paper.py` | A/B state, entry/exit ref/effective, gap/SL-first, timeout, funding lịch, PnL không trùng slippage, cap | [ ] |
| `test_ratelimit.py` | bucket, phân bổ 700/100/300, reserve, priority, concurrency, 429/418 + api_state + ramp, account chung limiter | [ ] |
| `test_external_data.py` (P6) | parse/normalize CoinPaprika/DexScreener, mapping contract/chain, ambiguous/unmatched, cache/stale, lỗi provider, limiter riêng | [ ] |
| `test_analysis.py` (P6) | risk score tất định, AI tắt/fail-open/schema/version/input_hash, không ảnh hưởng alert/paper | [ ] |
| `test_account_guard.py` | allowlist GET tài khoản, chặn POST/DELETE/endpoint lạ | [x] |
| `test_telegram_format.py` | format HTML ≤4096, escape, dedupe_key, TTL, retry/backoff | [ ] |

## Phụ lục B — Lệnh kiểm tra nhanh

```bash
# Compile & test (khi đã có code)
python -m compileall app
pytest -q

# Connectivity (CLI, không in token; exit 0 nếu REST+WS OK và Telegram không fail)
python -m app.services.connectivity

# Scan ad-hoc (khi có code P1; bắt buộc qua Gateway, tự check api_state/blocked_until)
python -m app.tools.scan --help

# Docker
docker compose config
docker compose up -d --build
docker compose logs -f app
curl -i http://127.0.0.1:8080/api/healthz

# API cần Basic Auth (dùng biến WEB_USERNAME/WEB_PASSWORD từ .env, không hard-code vào file)
curl -u "$WEB_USERNAME:$WEB_PASSWORD" -s http://127.0.0.1:8080/api/connectivity
curl -u "$WEB_USERNAME:$WEB_PASSWORD" -s http://127.0.0.1:8080/metrics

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
- [ ] Không dùng nguồn ngoài Binance cho **tín hiệu/universe/alert/outcome/paper**. Ngoại lệ duy nhất: enrichment đa sàn + AI **sau tín hiệu** (§16 kế hoạch), không sửa alert/paper/outcome, phải có nguồn/thời điểm/stale.
- [ ] Không dùng nến đang chạy cho tín hiệu/outcome/paper.
- [ ] Không dùng high/low nến trigger cho outcome.
- [ ] Không cộng slippage hai lần; không đánh giá win rate gồm EXPIRED.
- [ ] Không hạ chuẩn/đổi ngưỡng giữa kỳ để làm đẹp kết quả (PRL taker 0.64 bị bỏ có chủ ý — không hạ 0.65 ngay).
- [ ] Không thêm ML/AI cho tín hiệu, orderbook L2 cho tín hiệu, đa sàn cho tín hiệu, backtest engine trong v1.
- [ ] Không gọi REST Binance trực tiếp ngoài Gateway; không retry 429/418 ngay; không lách ban bằng `/time`/proxy/endpoint khác.
- [ ] Không gọi provider external cho coin không có signal; không scrape website vi phạm ToS; không để provider lỗi làm chặn alert.
- [ ] Không commit `.env`, secret, backup; không log key/token.
