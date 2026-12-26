# agents.md — Nguyên tắc coding & nguyên lý mã nguồn

**Dự án:** Pump-Short Radar (Binance USDⓈ-M Perpetual, paper-only)  
**Nguồn chuẩn:** `docs/ke-hoach-pump-short-radar.md` (v1.1) + `docs/task.md`  
**Đối tượng:** mọi coding agent/developer làm việc trong repo này.

> Thứ tự ưu tiên khi có mâu thuẫn: **triết lý lõi & logic trong kế hoạch v1.1** → `docs/task.md` → file này. Nếu phát hiện mâu thuẫn thật, **dừng code, cập nhật tài liệu trước**, không tự ý đổi luật/triết lý.

---

## 1. Bất biến của dự án (không được vi phạm)

1. **100% dữ liệu Binance.** Chỉ dùng Binance Futures public REST/WS (`fapi`/`fstream`), Binance spot asset products và Binance Alpha token list (BAPI công khai). **Không CoinGecko, CoinMarketCap, Glassnode, TradingView API hay nguồn ngoài.** Không gọi Binance trực tiếp từ browser.
2. **Paper only.** Không có code đặt/hủy/sửa lệnh thật, đòn bẩy, chuyển tiền. API key Binance (nếu có) chỉ là module tùy chọn **read-only**, tắt mặc định (`ENABLE_PRIVATE_ACCOUNT=false`), chỉ gọi allowlist endpoint GET tài khoản và phải đi qua cùng RateLimiter.
3. **Tín hiệu chỉ tính trên nến 1m đã đóng.** Không repaint, không dùng nến đang chạy để phát tín hiệu/outcome/paper. `trigger_time` = **close time** của nến kích hoạt (`open_time + 60_000`).
4. **Không look-ahead.** Outcome/paper chỉ xử lý các nến **sau** nến tín hiệu/entry. Không dùng high/low của nến kích hoạt cho outcome. Không hồi tố entry B/signal sau downtime.
5. **Luật tín hiệu:** `chg_5m ≥ 0.04`, `vol_ratio_5m ≥ 10`, `taker_buy_5m ≥ 0.65`, `qv_5m ≥ 30k`, `leg_duration_min ≤ 120`, `leg_gain_pct ≥ 0.05`, leg mới sau signal trước, cooldown 120' theo `trigger_time`, `leg_start_at >= last_signal_time`. Không thêm bộ lọc mới (OI/RSI/depth/ML…) khi chưa được cập nhật kế hoạch.
6. **"30'–2h" là khung quan sát, không phải cận dưới của leg.** Không tự thêm điều kiện `leg ≥ 30'`.
7. **Outcome cứng 120 phút** từ `trigger_time`, chỉ dùng nến `t+1..t+120`; hết hạn là chốt, không kéo dài. Thiếu dữ liệu sau 240' → `INCOMPLETE`, loại khỏi tỷ lệ nhãn.
8. **Paper A/B song song cho mỗi signal**, không DCA, không nhồi lệnh, không martingale, tối đa 1 vị thế/chiến lược/symbol. `PAPER_MAX_OPEN_PER_STRATEGY` mặc định `0` (không giới hạn); nếu bật >0 phải báo cáo riêng số signal bị bỏ.
9. **Slippage chỉ tính một lần**, nằm trong `entry_price`/`exit_price` hiệu dụng. Không cộng lại vào `cost_pct`. Luôn lưu `entry_ref_price`/`exit_ref_price` để recompute độ nhạy.
10. **Không sửa lịch sử bằng tay.** Không xóa/sửa signal, trade, notification đã ghi (trừ migration/housekeeping theo retention). Mọi sửa đổi phải qua code + test.

---

## 2. Quy ước thời gian & đơn vị (bắt buộc)

- Tất cả timestamp trong DB là **epoch milliseconds UTC (BIGINT)**. Container `TZ=UTC`. Chỉ đổi sang giờ VN (UTC+7) ở tầng format/UI/Telegram.
- Không dùng `datetime.now()` không có timezone; dùng một helper trung tâm (`now_ms()`), luôn UTC.
- Mọi mốc `trigger_time`, `detected_at`, `opened_at`, `confirmed_at`, `closed_at`, `peak_at`, `trough_at`, `expires_at`, `armed_until` là **close time** của nến. Riêng `leg_start_at` và `last_processed_bar`/`klines_1m.open_time` là **open_time**.
- Nến tín hiệu `t`: `trigger_time = open_time[t] + 60_000`. Nến sau tín hiệu: `t+1..t+120`.
- Cửa sổ lookback leg: **240 nến bao gồm nến tín hiệu** `[t−239..t]`.
- Đơn vị:
  - Tầng tính toán dùng tỷ lệ thập phân: `chg_5m=0.04`, `taker_buy_5m=0.65`, `funding_rate=-0.002`, `leg_gain=0.05`.
  - Config/env theo đơn vị người đọc: `SIG_CHG_5M_MIN_PCT=4.0` (%), `FLAG_FUNDING_NEG=-0.2` (%).
  - Cột DB có hậu tố `_pct` lưu **điểm phần trăm** (`4.25` = +4.25%), gồm cả `leg_gain_pct`, `pnl_pct_*`, `mfe_pct`, `mae_pct`.
  - `taker_buy_*`, `vol_ratio_*`, `funding_rate` lưu tỷ lệ thập phân.
  - Chuyển đổi **đúng một lần** ở boundary (config loader / repository / formatter); không trộn đơn vị trong cùng công thức.
- Luôn viết `60_000` (ms) thay vì magic number; đặt tên hằng số dùng chung.

---

## 3. Kiến trúc & nguyên lý mã nguồn

### 3.1 Kiến trúc bất biến
- **1 process Python 3.12** (FastAPI + asyncio background tasks), **1 MySQL 8.4**, **0 Redis**, **0 message queue rời**, **1 replica app**, `uvicorn --workers 1`.
- Giao tiếp nội bộ qua **DB + RAM**; không dựng thêm service khi chưa cần.
- UI: Jinja2 + vanilla JS + Lightweight Charts (vendor file tĩnh, không build Node).
- Task nền theo kế hoạch: `ws_markprice`, `ws_hot` (tùy chọn), `universe_refresh`, `mcap_refresh`, `poller`, `outcome_evaluator`, `paper_engine`, `telegram_outbox`, `housekeeping`, `account_sync` (tùy chọn, tắt mặc định).
- Mọi background task phải có vòng lặp lỗi riêng: một task chết không được kéo sập process; lỗi phải log + heartbeat cho `/api/healthz`.

### 3.2 Luồng dữ liệu một chiều, tất định
```
Binance WS/REST + BAPI
   → RateLimiter (fapi) / BAPI scheduler riêng
   → poller ghi klines_1m (chỉ nến đã đóng mới dùng cho logic)
   → indicators (hàm thuần)
   → signal engine → signals + notifications (cùng transaction)
   → outcome evaluator (nến t+1..t+120)
   → paper engine A/B (state machine từng nến)
   → stats / API / UI
```
- **Hàm thuần** cho indicators, label outcome, fill/exit paper, PnL: input rõ ràng, không I/O, không đọc DB/RAM toàn cục → dễ test, dễ tái lập.
- **Service** điều phối I/O/DB; **repository/query** gom SQL; **API route** chỉ validate + gọi service, không nhồi logic nghiệp vụ.
- **Single-flight** cho mỗi symbol poll; không chạy trùng task cùng symbol.
- **Idempotent:** unique DB keys `(symbol, trigger_time)`, `(signal_id, strategy)`, `notifications.dedupe_key`; upsert nến; restart phải hồi đúng trạng thái.

### 3.3 Tách module (giữ đúng cấu trúc)
| Thư mục/file | Trách nhiệm |
|---|---|
| `app/config.py` | Pydantic settings từ env + override `app_settings`, validate range; hằng số bất biến (`HORIZON=120`) |
| `app/db.py`, `models.py` | Engine/session async, ORM khớp `sql/001_schema.sql` |
| `app/binance/ratelimit.py` | Token bucket weight/phút + concurrency + reserve; ưu tiên ARMED/OPEN > HOT > WARM > COLD |
| `app/binance/rest.py` | Binance fapi client duy nhất: retry/backoff, đọc header weight, xử lý 429/418 |
| `app/binance/ws.py` | `!markPrice@arr@1s`, reconnect/heartbeat, parser chịu lỗi; hot stream tùy chọn |
| `app/services/universe.py` | exchangeInfo/ticker, pool CORE/UNKNOWN_WATCH, hysteresis |
| `app/services/token_info.py` | Alpha + asset products, cache payload, multiplier, mcap |
| `app/services/poller.py` | Lịch 3 tầng, budget slots, backfill, late/restart rules |
| `app/services/indicators.py` | Hàm thuần: chg, median, leg, score, taker-buy; guard chia 0 |
| `app/services/signals.py` | Luật PUMP, cooldown, cap, latency |
| `app/services/outcomes.py` | 120', peak/trough, label, INCOMPLETE |
| `app/services/paper.py` | State machine A/B, fill, fees, funding, PnL, MFE/MAE |
| `app/services/telegram.py` | Outbox + format Telegram |
| `app/services/stats.py` | Query GROUP BY/KPI; định nghĩa mẫu số |
| `app/services/account.py` | Tùy chọn read-only, allowlist GET, guard |
| `app/services/housekeeping.py` | Retention, backup meta, job heartbeat |
| `app/api/routes.py`, `ui_ws.py` | REST JSON + WS/SSE nội bộ |

Không tạo file kiểu `utils.py`/`helpers.py` chứa mọi thứ; helper phải đặt đúng domain.

---

## 4. Quy tắc theo từng miền

### 4.1 Binance REST/WebSocket & rate limit
- **Chỉ một RateLimiter duy nhất** cho mọi request `fapi` (poller, backfill, retry, account). Không có `httpx.get/post` gọi Binance trực tiếp ngoài `binance/rest.py`.
- Ngân sách mặc định: **≤1100 weight/phút** (limit 2400), chừa **≥100 weight/phút** dự phòng cho retry/backfill/account; poll định kỳ không được ăn vào reserve.
- Ước tính weight thực tế (đã kiểm chứng): `ticker/24hr` ~40, `klines limit=3` =1, `klines limit=241` =2, `fundingInfo` =1.
- `klines` poll: chỉ dùng `limit=3`; backfill `limit=241` rồi **bỏ nến đang chạy** để có đúng 240 nến đã đóng. Nến đang chạy chỉ hiển thị, không vào signal/outcome/paper.
- Tầng poll: COLD 60s lệch pha :02–:25; WARM 15s; HOT 5s. **Trade ARMED/OPEN luôn tối thiểu HOT**, không bị hạ tầng khi nghẽn budget. Symbol có trade/outcome PENDING vẫn được poll dù rời universe.
- Scheduler phải giới hạn slot WARM/HOT theo budget còn lại; ưu tiên `ARMED/OPEN > HOT > WARM > COLD`; khi chạm ~80% ngân sách: ngừng nhận WARM mới, giãn WARM, dừng backfill; không hạ ARMED/OPEN. COLD có thể giãn 90–120s + `limit=5` (vẫn weight 1) và bù đủ nến.
- Retry 5xx/timeout tối đa 3 lần backoff 0.5s/1.5s/4s + jitter; 429 tôn trọng `Retry-After`; **418** ưu tiên `Retry-After`, nếu không có thì dừng REST theo backoff 2→5→15→30 phút, không thử sớm; WS vẫn chạy.
- WS USDⓈ-M **bắt buộc dùng route đúng** (từ 2026-04-23): `/market` cho `!markPrice@arr@1s`, `@markPrice`, `@aggTrade`, `@kline_*`, `@ticker`, `@forceOrder`; `/public` cho `@bookTicker`, `@depth*`; `/private` cho user data. URL root `/ws` vẫn handshake OK nhưng chỉ push `/public` → stream `/market` im lặng không báo lỗi; luôn giám sát data frame (không chỉ trạng thái connect).
- WS reconnect exponential 1→2→4→…→30s + jitter; chủ động làm mới sau 23h; stale >60s → reconnect + `/api/healthz` đỏ; parser bỏ qua message lỗi/thiếu field, không throw chết task.
- `ws !markPrice@arr@1s`: `p` mark, `i` index, `r` funding, `T` next funding. **Không hardcode funding 4h**; dùng `T` + `fundingIntervalHours` từ `/fapi/v1/fundingInfo` (thiếu → 8h), lưu `funding_events` khi qua settlement.
- BAPI (Alpha + asset products) nằm ngoài `fapi`, dùng scheduler/limiter riêng, tần suất 1–3h, timeout 20s, cache payload/snapshot DB, lỗi dùng cache cũ tối đa 24h; không chặn alert.

### 4.2 Universe & market cap
- `exchangeInfo`: chỉ `contractType=PERPETUAL`, `quoteAsset=USDT`, `marginAsset=USDT`, `status=TRADING`, **`underlyingType=COIN`** (loại INDEX như BTCDOM/ALL).
- **Không cắt số mù mò khỏi baseAsset.** Chỉ áp dụng `contract_multiplier` tường minh: `1000*` → 1000, `1M*`/`1000000*` → 1_000_000; `1INCH`, `0G`, `2Z`, `4` giữ hệ số 1. Lưu `coin_mapping`, đối chiếu tỷ lệ giá spot/futures ≈ hệ số; lệch → không tự map, chờ sửa tay.
- `price_per_token_usd` = spot `c` → Alpha `price` → fallback `mark / contract_multiplier`. **Không nhân circulating supply với mark futures thô của hợp đồng 1000/1M.**
- `market_cap_usd = manual_mcap_usd ?? circulating_supply × price_per_token_usd`; lưu `mcap_price_source`, `mcap_stale`.
- Pool `CORE`: mcap known + `1M ≤ mcap ≤ 500M` + `qv24 ≥ MIN_QV24_USD` (nếu bật). Pool `UNKNOWN_WATCH` chỉ khi `USE_OI_PROXY_FOR_UNKNOWN=true` + OI notional trong 300k–30M + qv24; `market_cap_usd` vẫn NULL; alert chỉ khi `ALERT_UNKNOWN_MCAP=true`.
- Hysteresis chỉ cho coin đã ở CORE: loại khi **2 vòng `universe_refresh` (60s) liên tiếp** mcap `<0.8M` hoặc `>600M` hoặc qv24 `<0.8×MIN_QV24`; lưu `hysteresis_count`; `manual_mcap_usd` ưu tiên tuyệt đối.
- `ticker/24hr` 60s (weight ~40), `exchangeInfo` 12h/start, `fundingInfo` start + 12h.

### 4.3 Tín hiệu & Telegram
- Indicators theo đúng §5.1: `base_qv_1m = median(qv[t−64..t−5])`, cần ≥30 nến hợp lệ (nến qv=0 vẫn hợp lệ), **nếu `base_qv_1m=0` hoặc `qv_5m=0` → không đạt**, không chia 0.
- `leg_start_at` = **open_time** nến muộn nhất trong `[t−239..t]` có `low ≤ base_low×1.02`; nhánh "không tìm thấy" không tồn tại, không bịa `t−240m`; chưa đủ 240 nến thì dùng số nến hiện có nhưng phải đủ ≥65 nến baseline.
- `leg_duration_min = (trigger_time − leg_start_at)/60_000`; `leg_gain_pct = (close[t]/base_low − 1)×100` (điểm %). Không có cận dưới leg.
- Cooldown 120' tính giữa hai `trigger_time`; `leg_start_at >= last_signal_time`; `last_signal_time` = `trigger_time` của signal gần nhất **đã lưu** cho symbol (bất kể `alert_status`).
- **Backfill và nến lỡ quá `SIG_MAX_LATENCY_SEC=120` không bao giờ tạo signal/alert/paper.** Chỉ tạo signal khi nến đóng được xử lý trong ngưỡng.
- Score clamp 0..100: `40*clamp(chg_5m/0.10,0,1) + 30*clamp(log10(max(1,vol_ratio_5m))/2,0,1) + 30*clamp((taker_buy_5m−0.5)/0.3,0,1)`.
- Cap 20 alert/giờ (`SIG_MAX_ALERTS_PER_HOUR`) theo **thứ tự thời gian** (đếm `alert_status` QUEUED/SENT trong 60' theo `trigger_time`); vượt cap vẫn lưu signal + chạy paper/outcome với `alert_status=SUPPRESSED_CAP`. Không hứa "ưu tiên score cao" cho signal tương lai; chỉ chọn score trong backlog PENDING.
- Outbox: `dedupe_key` unique (`PUMP:{signal_id}`, `DUMP_CONFIRM:{signal_id}`, `DAILY:{date}`), enqueue cùng transaction với signal/trade; `expires_at` (mặc định 600s) → quá hạn `EXPIRED`, không gửi muộn; retry ≤3, 429 đọc `retry_after`; lưu attempts/next_attempt_at/error.
- Telegram: HTML parse mode, escape symbol/nội dung, ≤4096 ký tự, không gửi tin rỗng; 1 msg/s/chat; giờ VN chỉ ở formatter.

### 4.4 Outcome
- Chỉ nến `t+1..t+120` (close_time trong `(trigger_time, trigger_time+120']`); **không dùng high/low nến tín hiệu**.
- `peak_price = max(high[t+1..t+120])`; `peak_at` = close_time nến đạt peak sớm nhất. `trough_price = min(low[peak_bar+1..t+120])`; **không lấy low cùng nến đỉnh**. Peak ở nến cuối → `trough=NULL, max_dd=0, dump_duration=NULL`.
- `max_up_pct`, `max_dd_from_peak_pct`, `trough_vs_trigger_pct`, returns: **điểm phần trăm**.
- Nhãn chỉ gắn khi `outcome_status=DONE`: `XA`, `BAY_TIEP`, `VUA_LEN_VUA_XA`, `DI_NGANG` theo ngưỡng mặc định 5/5/2.
- Chốt `DONE` khi đủ 120 nến sau trigger + buffer 2'; nếu sau 240' từ `trigger_time` vẫn thiếu nến → `INCOMPLETE`, label NULL, loại khỏi tỷ lệ nhãn. Không mở rộng horizon.
- `INCOMPLETE` khác với `PENDING`: không được tính là `DI_NGANG`.

### 4.5 Paper A/B
- **A_IMMEDIATE:** entry tại close nến tín hiệu (`trigger_time`), `entry_ref=close[t]`, `entry_price=entry_ref×(1−slippage)`; stop `high_5m×1.01`; TP `entry_price×0.95`; hết hạn `trigger_time+60'`; chỉ xét nến `t+1..t+60`.
- **B_CONFIRM:** ARMED tới `trigger_time+90'`; `peak_ref` khởi tạo `high[t]` (đã biết tại trigger close), cập nhật `max(high[k])` mỗi nến đóng; xác nhận trên nến đóng `k≥t+1`: `close[k]/peak_ref−1 ≤ −0.02` **và** `taker_buy_3m[k] ≤ 0.45`; entry `close[k]` + slippage; stop `peak_ref×1.005`; TP `entry_price×0.95`; `expires_at = min(opened_at+60', trigger_time+120')`; quá 90' không xác nhận → `EXPIRED`; nến xác nhận lỡ quá `B_CONFIRM_MAX_LAG_SEC=30` → `EXPIRED/MISSED_DATA`, **không retro-entry**.
- **Thoát lệnh:** theo từng nến sau entry, thứ tự: (1) gap open: `open≥stop` → SL tại open; `open≤TP` → TP tại open; (2) không gap: cả stop & TP trong nến → **SL trước**; còn lại chạm mức nào khớp mức đó; (3) nến cuối `close_time==expires_at` chưa chạm → TIME tại close; (4) `exit_price = exit_ref×(1+slip)`.
- **Phí:** `fees_usd = notional×fee_rate×(1+exit_price/entry_price)`; `qty=notional/entry_price`.
- **Funding:** các settlement `t_f ∈ (opened_at, closed_at]`; `funding_usd += qty×mark(t_f)×rate(t_f)` (dương = short nhận, âm = short trả); lưu `funding_events`.
- **PnL:** `pnl_pct_gross=(entry_price−exit_price)/entry_price×100` (đã gồm slippage); `fee_pct=fees_usd/notional×100`; `funding_pct=funding_usd/notional×100` (có dấu); `pnl_pct_net = gross − fee_pct + funding_pct`; `pnl_usd = notional×net/100`. **Không trừ slippage lần hai.**
- Trạng thái: `ARMED → OPEN → CLOSED(exit_reason TP/SL/TIME)` hoặc `EXPIRED`/`CANCELLED` (không có PnL). `slippage_usd` chỉ audit.
- Restart: OPEN replay nến thiếu đúng thứ tự; ARMED không retro-entry; unique `(signal_id, strategy)`.
- MFE/MAE clamp ≥0, tính từ `entry_price` hiệu dụng; độ nhạy slippage recompute xấp xỉ từ ref prices (ghi rõ là xấp xỉ, không phải kết quả chính).
- Stats chỉ tính win rate/expectancy/PF/DD trên trade **CLOSED**; báo cáo riêng fill rate của B, expectancy mỗi signal, EXPIRED/CANCELLED, số signal bị bỏ nếu cap max open >0.

### 4.6 Database & config
- MySQL 8.4, `utf8mb4_0900_ai_ci`, UTC, InnoDB; timestamp BIGINT ms; schema khởi tạo `sql/001_schema.sql` mount vào `/docker-entrypoint-initdb.d:ro`.
- DDL thay đổi phải có file migration tuần tự `sql/00x_*.sql`; không sửa DB production bằng tay không ghi lại.
- Dùng SQLAlchemy 2 async + tham số hóa; không nối chuỗi SQL; gom query stats vào `stats.py`/repository; tránh N+1; ghi theo lô/upsert; transaction ngắn.
- Không lưu tick WS từng giây vào DB; chỉ lưu nến đóng + signal/trade/notification/outcome. Retention `klines_1m` 45–60 ngày, xóa theo batch.
- Config: env làm mặc định, `app_settings` DB ghi đè, hot-reload mỗi 10s; validate range khi load/lưu. `OUTCOME_HORIZON_MIN=120` là hằng số cố định, không sửa nóng. Các tham số khác đúng tên trong kế hoạch §10.
- Tên env thống nhất: `TELEGRAM_CHAT_ID`, `TELEGRAM_BOT_TOKEN` (không `ALERT_CHAT_ID`); prefix `SIG_` cho tham số signal.

### 4.7 API/UI/security
- Auth: HTTP Basic cho toàn bộ UI/API; **miễn `/api/healthz`** (Docker healthcheck gọi không auth). Không expose MySQL ra host.
- Secrets chỉ trong `.env` (quyền 600) hoặc secret file; **không commit `.env`**, không log key/signature/token, không gửi về browser; `.env.example` chỉ chứa placeholder.
- Browser không gọi Binance trực tiếp; mọi dữ liệu qua backend `/api/*` và `/ws/live`.
- API trả epoch ms hoặc ISO UTC + chuỗi giờ VN; phân trang `page`, `page_size ≤ 200`; validate mọi input.
- Health `/api/healthz`: DB, WS age, poller heartbeat, queue Telegram (không tính EXPIRED), job lỗi; `/metrics` debug text.
- Module My Account (nếu làm): guard allowlist GET tài khoản, chặn POST/DELETE/mọi endpoint đặt/hủy/chuyển tiền; test `test_account_guard.py` bắt buộc.

---

## 5. Coding standards

- **Python 3.12**, `from __future__ import annotations`, type hints đầy đủ cho public function/method; cấm `Any` tràn lan nếu có thể định nghĩa type rõ.
- **Đặt tên:** module/biến/function tiếng Anh `snake_case`; class `PascalCase`; hằng số `UPPER_SNAKE`; tên theo đơn vị: `_ms`, `_pct`, `_rate`, `_ratio`, `_usd`. Comment/docstring tiếng Việt ngắn gọn; UI/Telegram tiếng Việt; log dùng key tiếng Anh ổn định.
- **Không magic number**: đưa ngưỡng/thời lượng vào config/hằng số có tên; tham chiếu mục kế hoạch trong docstring khi logic phức tạp.
- **Không silent failure:** không `except Exception: pass`; log kèm context (symbol, job, task), phân loại lỗi; lỗi nghiệp vụ không làm chết task nền.
- **Không blocking event loop:** I/O dùng async; tính toán nặng (median/loop lớn) gọn, nếu nặng đẩy `asyncio.to_thread`.
- **Không side effect trong hàm thuần:** indicators/outcome/paper fill không đọc DB, không gọi network, không dùng `now()` bên trong (truyền thời gian vào).
- **Đối xứng & tất định:** sắp xếp ổn định khi tie (peak/trough chọn nến đầu tiên); thứ tự xử lý nến luôn tăng dần; không phụ thuộc thứ tự dict/async.
- **SQL:** cột `_pct`/ratio rõ ràng; dùng bind params; index theo schema; mọi write idempotent (unique/upsert) khi có thể.
- **Format/lint:** code sạch, nhất quán; nếu thêm tool (ruff/black) cấu hình trong repo và không đổi style ngoài phạm vi task. Trước khi xong: `python -m compileall app` + `pytest` xanh.
- **Không log dữ liệu nhạy cảm:** token, API secret, signature, Authorization header, mật khẩu.
- **Comment:** giải thích **vì sao** (logic thời gian/đơn vị/dấu funding/look-ahead) hơn là kể lại code; giữ comment khớp hành vi.

---

## 6. Kiểm thử (bắt buộc)

- Unit test cho mọi hàm thuần và rule quan trọng; dùng fixture nến dựng sẵn, **không gọi mạng Binance thật** trong unit test.
- Integration/soak tách riêng, có mark hoặc script; mock WS server message lỗi/thiếu field.
- Mỗi PR/task phải có test cho happy path + edge cases + ca âm (không signal khi thiếu điều kiện, không entry khi lag, không double count slippage, 418 không spam…).
- Bắt buộc giữ xanh các test đã nêu trong `docs/task.md` và kế hoạch §12.2:
  - indicators: units/clamp/guard chia 0.
  - universe: INDEX, multiplier 1000/1M, 1INCH/0G/2Z/4, nguồn giá, hysteresis, unknown pool.
  - leg: cửa sổ 240 gồm nến t, duration +1 phút, grind bị loại, leg 23' pass, new-leg `>=`.
  - signals: đủ/thiếu điều kiện, cooldown theo trigger_time, cap FIFO, latency, unique.
  - outcomes: loại high/low nến trigger, trough sau đỉnh, peak cuối, INCOMPLETE, xả sau 120' không phải XA.
  - paper: PnL không double slippage, fee/funding sign, gap/SL-first, timeout, B arm 90, hard timeout 120, B missed → EXPIRED, funding lịch 1h/4h/8h, slippage sensitivity, unique.
  - ratelimit: bucket, reserve, 429/418, ưu tiên ARMED/OPEN.
  - account guard, telegram format/dedupe/TTL.
- Test phải **tất định**: cố định clock/fixture thời gian; không phụ thuộc timezone máy; không flaky do `sleep` thật.
- Khi sửa logic, cập nhật test tương ứng trong cùng thay đổi; không xóa test để pass tạm.

---

## 7. Quy trình làm việc & Definition of Done

1. Đọc đúng phase trong `docs/task.md`, kế hoạch liên quan và file này trước khi code.
2. Chỉ làm trong phạm vi task; không thêm tính năng ngoài kế hoạch (ML, depth, multi-exchange, auto-trade, DCA…).
3. Code → test → chạy thử local (nếu được) → cập nhật checklist `docs/task.md` (đánh `[x]` chỉ khi có bằng chứng/test) → ghi chú kết quả.
4. Không thay đổi tham số/chiến lược giữa lúc chạy paper để "làm đẹp" số liệu; thay đổi phải ghi log, chạy lại đủ mẫu.
5. Không commit dữ liệu backup, `.env`, secret, file rác IDE/venv.
6. Trước khi kết thúc: `pytest` xanh, `docker compose config` hợp lệ (nếu sửa compose), không còn TODO ẩn trong logic tín hiệu/paper, `docs/task.md` phản ánh đúng trạng thái.
7. Nếu phát hiện kế hoạch có lỗi/mâu thuẫn: ghi rõ trong ghi chú task/review và cập nhật kế hoạch trước khi code theo hướng mới; **không tự đổi triết lý lõi**.

---

## 8. Danh sách cấm (anti-pattern checklist)

- [ ] Dùng CoinGecko/CMC/nguồn ngoài Binance.
- [ ] Gọi Binance ngoài RateLimiter hoặc bỏ qua header weight.
- [ ] Dùng nến đang chạy để phát signal/outcome/paper.
- [ ] Dùng high/low của nến kích hoạt trong outcome.
- [ ] Tính `trigger_time` từ open_time thay vì close time.
- [ ] Backfill/lỡ dữ liệu quá `SIG_MAX_LATENCY_SEC` vẫn tạo signal hoặc B entry hồi tố.
- [ ] Hardcode funding 4h hoặc tính funding trên notional entry.
- [ ] Nhân supply với mark futures thô cho contract 1000/1M; cắt tiền tố số bằng regex mù mò.
- [ ] Cộng slippage hai lần; không lưu ref price.
- [ ] Dùng `EXPIRED`/`CANCELLED` vào win rate; dùng `INCOMPLETE` như `DI_NGANG`.
- [ ] Gửi Telegram trùng/quá hạn; không có dedupe key.
- [ ] Đặt lệnh thật / thêm endpoint giao dịch / DCA / martingale.
- [ ] Log secret hoặc commit `.env`.
- [ ] Xóa/sửa test hoặc dữ liệu lịch sử để pass.
