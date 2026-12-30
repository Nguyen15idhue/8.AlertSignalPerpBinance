# agents.md — Nguyên tắc coding & nguyên lý mã nguồn

**Dự án:** Pump-Short Radar (Binance USDⓈ-M Perpetual, paper-only)  
**Nguồn chuẩn:** `docs/ke-hoach-pump-short-radar.md` (v1.2) + `docs/task.md`  
**Đối tượng:** mọi coding agent/developer làm việc trong repo này.

> Thứ tự ưu tiên khi có mâu thuẫn: **triết lý lõi & logic trong kế hoạch v1.2** → `docs/task.md` → file này. Nếu phát hiện mâu thuẫn thật, **dừng code, cập nhật tài liệu trước**, không tự ý đổi luật/triết lý.

---

## 1. Bất biến của dự án (không được vi phạm)

1. **Tín hiệu/universe/alert/outcome/paper = 100% dữ liệu Binance.** Chỉ dùng Binance Futures public REST/WS (`fapi`/`fstream`), Binance spot asset products và Binance Alpha token list (BAPI công khai). **Không CoinGecko/CoinMarketCap/Glassnode/TradingView/nguồn ngoài cho các phần này.** Không gọi Binance trực tiếp từ browser. *Ngoại lệ v1.2 có kiểm soát:* lớp **enrichment đa sàn/AI sau tín hiệu** (kế hoạch §16) được phép gọi API đa sàn/DEX/aggregator để hiển thị/phân tích rủi ro, nhưng **không được** thay đổi điều kiện tín hiệu/alert/paper/outcome; phải ghi nguồn + thời điểm + stale/missing; AI tắt mặc định; lỗi nguồn ngoài không chặn alert. *Ngoại lệ P6 bổ sung 30/12/2026 — **AI Chat (§16.10)**: trợ lý hỏi đáp tự do, read-only, người dùng chủ động hỏi mọi coin/chủ đề, được đọc mọi dữ liệu hệ thống và tra cứu/cào dữ liệu công khai bên ngoài để phân tích; không gán rule/schema nội dung cho câu trả lời; không thay đổi tín hiệu/alert/paper/outcome.*
2. **Paper only.** Không có code đặt/hủy/sửa lệnh thật, đòn bẩy, chuyển tiền. API key Binance (nếu có) chỉ là module tùy chọn **read-only**, tắt mặc định (`ENABLE_PRIVATE_ACCOUNT=false`), chỉ gọi allowlist endpoint GET tài khoản và phải đi qua cùng RateLimiter.
3. **Tín hiệu chỉ tính trên nến 1m đã đóng.** Không repaint, không dùng nến đang chạy để phát tín hiệu/outcome/paper. `trigger_time` = **close time** của nến kích hoạt (`open_time + 60_000`).
4. **Không look-ahead.** Outcome/paper chỉ xử lý các nến **sau** nến tín hiệu/entry. Không dùng high/low của nến kích hoạt cho outcome. Không hồi tố entry B/signal sau downtime.
5. **Luật tín hiệu:** `chg_5m ≥ 0.04`, `vol_ratio_5m ≥ 10`, `taker_buy_5m ≥ 0.65`, `qv_5m ≥ 30k`, `leg_duration_min ≤ 120`, `leg_gain_pct ≥ 0.05`, leg mới sau signal trước, cooldown 120' theo `trigger_time`, `leg_start_at >= last_signal_time`. Không thêm bộ lọc mới (OI/RSI/depth/ML…) khi chưa được cập nhật kế hoạch.
6. **"30'–2h" là khung quan sát, không phải cận dưới của leg.** Không tự thêm điều kiện `leg ≥ 30'`.
7. **Outcome cứng 120 phút** từ `trigger_time`, chỉ dùng nến `t+1..t+120`; hết hạn là chốt, không kéo dài. Thiếu dữ liệu sau 240' → `INCOMPLETE`, loại khỏi tỷ lệ nhãn.
8. **Paper A/B song song cho mỗi signal**, không DCA, không nhồi lệnh, không martingale, tối đa 1 vị thế/chiến lược/symbol. `PAPER_MAX_OPEN_PER_STRATEGY` mặc định `0` (không giới hạn); nếu bật >0 phải báo cáo riêng số signal bị bỏ.
9. **Slippage chỉ tính một lần**, nằm trong `entry_price`/`exit_price` hiệu dụng. Không cộng lại vào `cost_pct`. Luôn lưu `entry_ref_price`/`exit_ref_price` để recompute độ nhạy.
10. **Không sửa lịch sử bằng tay.** Không xóa/sửa signal, trade, notification đã ghi (trừ migration/housekeeping theo retention). Mọi sửa đổi phải qua code + test.
11. **Rate limit một cửa, không lách ban.** Mọi request `fapi` (app, retry, account, backfill, script/notebook) phải qua Gateway/RateLimiter duy nhất; tổng ≤ **1.100 weight/phút = production 700 + reserve 100 + ad-hoc 300**. `429`/`418` ghi `api_state.blocked_until` DB dùng chung, tôn trọng `Retry-After`, **không retry ngay**, dừng toàn bộ REST kể cả `/time`, **không lách bằng proxy/endpoint**; sau ban chạy 50% trong 10 phút; DB lỗi khi đọc state → fail-closed. Không gọi `fapi` trực tiếp ngoài Gateway.
12. **Enrichment/AI tách khỏi lõi.** Enrichment tự động chỉ chạy cho coin đã đạt điều kiện/có signal; không gọi cho toàn universe; dữ liệu ngoài/AI không tham gia universe/signal/alert/paper/outcome; provider lỗi/timeout → cache/stale/missing, không chặn alert. **AI Chat (§16.10)** là kênh hỏi đáp on-demand read-only: được hỏi mọi coin/chủ đề, đọc mọi dữ liệu nghiệp vụ + web ngoài, nhưng tuyệt đối không ghi/sửa dữ liệu lõi, không đổi settings, không đặt lệnh, không lộ secret và không ảnh hưởng alert/paper/outcome.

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
- Task nền theo kế hoạch: `ws_markprice`, `ws_hot` (tùy chọn), `universe_refresh`, `mcap_refresh`, `poller`, `outcome_evaluator`, `paper_engine`, `telegram_outbox`, `housekeeping`, `account_sync` (tùy chọn, tắt mặc định), `signal_context` (chỉ signal, §16), `analysis_worker` (§16, tắt mặc định), `ai_chat` (on-demand read-only khi người dùng hỏi, §16.10, tắt mặc định).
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
   (nhánh phụ, sau signal, không chặn trên: signal_context → external_snapshot → analysis_worker → UI tab Phân tích)
   (nhánh phụ P6, do người dùng hỏi, read-only: ai_chat → tools DB/API/RAM + web/market/klines ngoài → OpenCode Go free-form → /chat)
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
| `app/binance/ratelimit.py` | Token bucket weight/phút; phân bổ production 700 / reserve 100 / ad-hoc 300 + concurrency; ưu tiên ARMED/OPEN > HOT > WARM > COLD > backfill > ad-hoc; trạng thái 429/418 dùng chung |
| `app/binance/rest.py` | Gateway REST `fapi` duy nhất mọi caller: retry/backoff, đọc header `X-MBX-USED-WEIGHT-1M`, check `api_state.blocked_until` trước mỗi request, xử lý 429/418 (retry-after, fallback 2→5→15→30, ramp 50%/10'), fail-closed khi DB lỗi |
| `app/binance/ws.py` | `!markPrice@arr@1s`, reconnect/heartbeat, parser chịu lỗi; hot stream tùy chọn |
| `app/services/external_data.py` | (§16) adapter đa sàn/DEX (CoinPaprika, DexScreener, tùy chọn khác) → `external_asset_map`/`external_snapshot`; limiter riêng, cache, missing/stale; **không ảnh hưởng alert** |
| `app/services/analysis.py` | (§16) risk score tất định + AI brief có schema/version; lưu `signal_analysis`; không sửa signal/alert/paper/outcome |
| `app/services/ai_chat.py` | (§16.10) AI Chat tổng quát free-form: system prompt vai trò + tool read-only DB/API/RAM + web/market/klines ngoài, multi-step tool loop, streaming OpenCode Go, lưu session/message/tool_call; **không gán rule/schema nội dung**, không ghi core, không lộ secret |
| `app/tools/scan.py` | CLI ad-hoc/backfill duy nhất; bắt buộc qua Gateway; check `api_state`, ước lượng weight/ETA, chia batch ≤ad-hoc 300/phút, advisory lock chống chạy song song |
| `app/services/universe.py` | exchangeInfo/ticker, pool CORE/UNKNOWN_WATCH, hysteresis |
| `app/services/token_info.py` | Alpha + asset products, cache payload, multiplier, mcap |
| `app/services/poller.py` | Lịch 3 tầng, budget slots, backfill, late/restart rules |
| `app/services/indicators.py` | Hàm thuần: chg, median, leg, score, taker-buy; guard chia 0 |
| `app/services/signals.py` | Luật PUMP, cooldown, cap, latency, near-miss log (không alert/paper; giữ ngưỡng 0.65) |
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
- **Chỉ một Gateway/RateLimiter duy nhất** cho mọi request `fapi` (poller, backfill, retry, account, `tools/scan.py`, test/notebook). Không có `httpx.get/post`/`curl`/`requests` gọi Binance trực tiếp ngoài `binance/rest.py`. P0 connectivity phải chuyển qua Gateway hoặc bỏ qua REST check khi đang `blocked`.
- Ngân sách mặc định (v1.2): tổng **≤1100 weight/phút** (limit 2400) = **production scheduled 700** + **reserve 100** + **ad-hoc/backfill 300**. Poll định kỳ không được ăn vào reserve; ad-hoc chỉ dùng phần trống sau production+reserve, dừng job mới khi production+reserve >70% tổng (770/phút). `RESERVE` chỉ dùng retry/reconcile/account burst/khẩn cấp.
- Ước tính weight thực tế (đã kiểm chứng): `ticker/24hr` ~40, `klines limit=3` =1, `klines limit=241` =2, `fundingInfo` =1.
- `klines` poll: chỉ dùng `limit=3`; backfill `limit=241` rồi **bỏ nến đang chạy** để có đúng 240 nến đã đóng. Nến đang chạy chỉ hiển thị, không vào signal/outcome/paper.
- Tầng poll: COLD 60s lệch pha :02–:25; WARM 15s; HOT 5s. **Trade ARMED/OPEN luôn tối thiểu HOT**, không bị hạ tầng khi nghẽn budget. Symbol có trade/outcome PENDING vẫn được poll dù rời universe.
- Scheduler phải giới hạn slot WARM/HOT để production ≤700; ưu tiên `ARMED/OPEN > HOT > WARM > COLD > backfill > ad-hoc`; không hạ ARMED/OPEN (nếu vượt slot dùng reserve trước). COLD có thể giãn 90–120s + `limit=5` (vẫn weight 1) và bù đủ nến.
- Retry 5xx/timeout tối đa 3 lần backoff 0.5s/1.5s/4s + jitter (mỗi retry qua limiter + check block). **429**: đọc `Retry-After` (fallback 60s) + jitter, ghi `api_state` reason 429, dừng mọi request mới tới hết hạn, không retry ngay. **418**: ưu tiên `retry-after`; thiếu/sai → fallback 2→5→15→30 phút theo `ban_count`; cộng `BAN_COOLDOWN_EXTRA_SEC=60`; ghi `blocked_until`/`ban_count`/`last_418_at`; dừng **toàn bộ** REST kể cả `/time`; tái phạm trong 24h nhân đôi (cap `BAN_MAX_WAIT_MIN=60`), reset sau 24h sạch; WS vẫn chạy. Sau ban: `ramp_until=blocked_until+10'`, toàn hệ thống ≤50% (550 weight/phút), concurrency 1 đến hết ramp. Ghi atomic `blocked_until=max(existing,new)`; nhiều process cùng đọc `api_state`.
- Header `X-MBX-USED-WEIGHT-1M`: limiter lấy `max(weight_nội_bộ, header_server)` sau mỗi response; retry/account/ad-hoc tính chung.
- **Không gọi `/fapi/v1/time` (hay bất kỳ `fapi` nào) khi `blocked_until` còn hiệu lực**; dùng clock local/NTP; DB lỗi khi đọc `api_state` → fail-closed (không gửi request); healthz báo đỏ khi đang ban; không lách proxy/endpoint.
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
- Backfill và nến lỡ quá `SIG_MAX_LATENCY_SEC=120` không bao giờ tạo signal/alert/paper. Chỉ tạo signal khi nến đóng được xử lý trong ngưỡng. Nến lỡ vì ban 429/418 ghi `missed_bars` kèm lý do `RATE_LIMIT_BAN`, không tạo signal hồi tố.
- **PRL/ngưỡng taker (quyết định 30/12/2026):** `taker_buy_5m=0.64 < 0.65` → không signal/alert/paper; không mở luồng riêng, không hạ ngưỡng ngay; ghi `signal_near_misses` (chỉ quan sát, retention 30 ngày) để đánh giá sau 3–4 tuần; đổi ngưỡng phải cập nhật kế hoạch + ghi log + chạy lại đủ mẫu.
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
- Config: env làm mặc định, `app_settings` DB ghi đè, hot-reload mỗi 10s; validate range khi load/lưu. `OUTCOME_HORIZON_MIN=120` là hằng số cố định, không sửa nóng. Các tham số khác đúng tên trong kế hoạch §10 (rate limit mới: `PROD_WEIGHT_BUDGET_PER_MIN=700`, `REST_RESERVE_WEIGHT_PER_MIN=100`, `ADHOC_WEIGHT_BUDGET_PER_MIN=300`, `ADHOC_MAX_WEIGHT_PER_RUN=600`, `BAN_COOLDOWN_EXTRA_SEC=60`, `BAN_MAX_WAIT_MIN=60`, `RATE_LIMIT_JITTER_SEC=5`, `RESUME_AFTER_BAN_FACTOR=0.5`, `RESUME_RAMP_MIN=10`; enrichment/AI §10.6). Khi thêm env phải cập nhật `.env.example`, `.env` local (chỉ placeholder/không commit), `config.py` và test env key/comment.
- Tên env thống nhất: `TELEGRAM_CHAT_ID`, `TELEGRAM_BOT_TOKEN` (không `ALERT_CHAT_ID`); prefix `SIG_` cho tham số signal.

### 4.7 API/UI/security
- Auth: HTTP Basic cho toàn bộ UI/API; **miễn `/api/healthz`** (Docker healthcheck gọi không auth). Không expose MySQL ra host.
- Secrets chỉ trong `.env` (quyền 600) hoặc secret file; **không commit `.env`**, không log key/signature/token, không gửi về browser; `.env.example` chỉ chứa placeholder.
- Browser không gọi Binance trực tiếp; mọi dữ liệu qua backend `/api/*` và `/ws/live`.
- API trả epoch ms hoặc ISO UTC + chuỗi giờ VN; phân trang `page`, `page_size ≤ 200`; validate mọi input.
- Health `/api/healthz`: DB, WS age, poller heartbeat, queue Telegram (không tính EXPIRED), job lỗi, **`api_state` (blocked_until/remaining/ramp_until/ban_count → đỏ khi đang ban)**; `/metrics` debug text (weight prod/reserve/adhoc, blocked_remaining, external_context pending/failed).
- Module My Account (nếu làm): guard allowlist GET tài khoản, chặn POST/DELETE/mọi endpoint đặt/hủy/chuyển tiền; test `test_account_guard.py` bắt buộc.

### 4.8 Enrichment đa sàn & AI sau tín hiệu (kế hoạch §16)
- **Chỉ chạy cho coin đã đạt điều kiện/có signal**; không gọi provider cho toàn universe; job `signal_context` idempotent theo `(signal_id, provider)`, cache theo `base_asset` 30 phút; alert PUMP/DUMP_CONFIRM và paper/outcome **không chờ** và **không đổi** vì enrichment.
- Adapter provider (CoinPaprika, DexScreener, tùy chọn CoinGecko/CMC/CryptoCompare) dùng limiter riêng (`EXTERNAL_MAX_REQUESTS_PER_MIN=30`, không tính vào ngân sách `fapi`), timeout ngắn, retry có backoff, tôn trọng 429/ToS; không scrape website; key để `.env` quyền 600, không log/gửi browser.
- Map token ưu tiên contract/chain từ Alpha/spot; `ambiguous`/`unmatched` → không lấy số, đánh dấu `missing_data`; snapshot lưu `provider`, `fetched_at`, `stale`, `summary/venues/dex_pools/risk_metrics`.
- Risk metrics tất định tính trước (Binance share, top-1 venue share, HHI, DEX liquidity, turnover, price divergence…); AI (**OpenCode Go** — `AI_PROVIDER=opencode-go`, `AI_BASE_URL=https://opencode.ai/inference/go`, mặc định `AI_MODEL=deepseek-v4.1-flash`, key `oc_sk_...` trong `.env`, `.env` local bật `ENABLE_AI_ANALYSIS=true`) chỉ diễn giải trên snapshot có cấu trúc: gọi `POST {AI_BASE_URL}/openai/v1/chat/completions` với header `Authorization: Bearer`, `x-opencode-session` stable, `User-Agent` riêng của app; output JSON schema, lưu model/prompt_version/input_hash/latency/cost, timeout/fail-open, giới hạn `AI_MAX_CALLS_PER_DAY=100`, phòng prompt injection, không cấp tool, không sửa alert/paper/outcome; 401/403 → log + tạm tắt AI, 429 đọc `retry-after`/cooldown.
- Nguồn ngoài lỗi/timeout/429 → cache còn hạn/stale hoặc `missing_data`; **không exception chết task, không chặn alert**. Nếu chưa bật P6, không được tự thêm nguồn ngoài.
- **AI Chat tổng quát (§16.10, P6-11→P6-16, bổ sung 30/12/2026):** trang `/chat` + `app/services/ai_chat.py`. **Không gán rule/schema/risk_level/template nội dung cho câu trả lời** — chỉ system prompt mô tả vai trò (trợ lý phân tích dữ liệu Pump-Short Radar) + dữ liệu/tool; hướng dẫn trả lời đúng trọng tâm, ngắn gọn, nêu nguồn/thời điểm, nói rõ khi thiếu dữ liệu. Tool read-only: đọc **mọi bảng nghiệp vụ** (SELECT/SHOW/EXPLAIN, timeout/row limit, chặn DML/DDL/secret), RAM live/health/metrics/logs redacted, helper indicators/outcomes/paper/stats, account data chỉ khi module bật; tool ngoài: `web_search`/`web_fetch`/cào trang công khai theo yêu cầu, market APIs (CoinPaprika/DexScreener/CoinGecko/CMC/…), nến Binance lịch sử qua Gateway ad-hoc (check `api_state`, không lách ban). Nguồn/tool kết quả kèm `source/fetched_at/stale/cache`; lỗi tool/provider fail-open (vẫn trả lời bằng dữ liệu có). Lưu `ai_chat_sessions/ai_chat_messages/ai_chat_tool_calls`; `AI_CHAT_MODEL` (OpenCode Go), streaming SSE, tool loop tới `AI_CHAT_MAX_TOOL_STEPS`; giới hạn token/call/ngày/timeout là kỹ thuật vận hành, không phải rule nội dung. Không ghi/sửa `signals/paper_trades/outcomes/settings`, không đặt lệnh, không lộ `.env`/API key/secret/signature; không gửi secret ra provider. Khác với AI brief P6-07 có schema cố định cho signal.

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
  - ratelimit: bucket, phân bổ 700/100/300, reserve, 429/418 + `api_state.blocked_until`/ramp, process thứ hai/script thấy block, restart khi ban, DB lỗi fail-closed, ưu tiên ARMED/OPEN, header weight.
  - signals: near-miss PRL taker 0.64 không signal/alert/paper (ghi near-miss), không nới ngưỡng 0.65.
  - account guard, telegram format/dedupe/TTL.
  - external/analysis (P6): parse/normalize provider, map contract/chain/ambiguous, cache/stale/lỗi provider, limiter riêng, AI tắt/fail-open/schema/version/input_hash, không đổi alert/paper/outcome.
  - ai_chat (P6): system prompt chỉ vai trò (không rule/schema nội dung), DB tool read-only chặn ghi/xóa/DDL/secret, web/market/klines mock + lỗi fail-open, streaming/tool loop/session, cap token/call, không đổi lõi/alert, không lộ secret.
- Test phải **tất định**: cố định clock/fixture thời gian; không phụ thuộc timezone máy; không flaky do `sleep` thật.
- Khi sửa logic, cập nhật test tương ứng trong cùng thay đổi; không xóa test để pass tạm.

---

## 7. Quy trình làm việc & Definition of Done

1. Đọc đúng phase trong `docs/task.md`, kế hoạch liên quan và file này trước khi code.
2. Chỉ làm trong phạm vi task; không thêm tính năng ngoài kế hoạch (ML cho tín hiệu, depth, multi-exchange cho tín hiệu, auto-trade, DCA…). Enrichment đa sàn/AI chỉ trong phạm vi §16/P6, tắt được, không ảnh hưởng alert.
3. Code → test → chạy thử local (nếu được) → cập nhật checklist `docs/task.md` (đánh `[x]` chỉ khi có bằng chứng/test) → ghi chú kết quả.
4. Không thay đổi tham số/chiến lược giữa lúc chạy paper để "làm đẹp" số liệu; thay đổi phải ghi log, chạy lại đủ mẫu.
5. Không commit dữ liệu backup, `.env`, secret, file rác IDE/venv.
6. Trước khi kết thúc: `pytest` xanh, `docker compose config` hợp lệ (nếu sửa compose), không còn TODO ẩn trong logic tín hiệu/paper, `docs/task.md` phản ánh đúng trạng thái.
7. Nếu phát hiện kế hoạch có lỗi/mâu thuẫn: ghi rõ trong ghi chú task/review và cập nhật kế hoạch trước khi code theo hướng mới; **không tự đổi triết lý lõi**.

---

## 8. Danh sách cấm (anti-pattern checklist)

- [ ] Dùng CoinGecko/CMC/nguồn ngoài Binance cho **tín hiệu/universe/alert/outcome/paper**. *(Enrichment đa sàn/AI sau tín hiệu §16 là ngoại lệ duy nhất, phải tách khỏi lõi, có nguồn/thời điểm/stale, không sửa alert/paper/outcome.)*
- [ ] Gọi Binance ngoài Gateway/RateLimiter; gọi `fapi` (kể cả `/time`) khi `api_state.blocked_until` còn hiệu lực; bỏ qua header weight; retry 429/418 ngay; không ghi block DB dùng chung; lách ban bằng proxy/endpoint.
- [ ] Gọi provider external cho coin không có signal hoặc scrape website cho enrichment tự động, hoặc để provider ngoài/AI sửa signal/alert/paper/outcome. *(Riêng tool web của AI Chat §16.10 được phép fetch/cào trang công khai theo yêu cầu người dùng, read-only, không ảnh hưởng lõi.)*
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
- [ ] Hạ ngưỡng tín hiệu (ví dụ taker 0.65) chỉ vì một ca đơn lẻ khi chưa đủ mẫu/ghi log.
