# Review kế hoạch "Pump-Short Radar" — v1.0 → v1.1

**Ngày review:** 26/12/2026  
**Tài liệu được sửa:** `docs/ke-hoach-pump-short-radar.md` (nâng lên v1.1)  
**Phạm vi:** rà soát logic, số học, thời gian, ràng buộc dữ liệu Binance thực tế và tính nhất quán nội bộ.  
**Không thay đổi triết lý lõi:** 100% dữ liệu Binance, không CoinGecko; tín hiệu trên nến 1m đã đóng; chỉ bắt cú bơm ngắn leg ≤120'; outcome cứng 120'; paper A/B song song, không DCA, không đặt lệnh thật, không backtest quá khứ.

---

## 1. Các lỗi nghiêm trọng (sai logic/số học)

| # | Vấn đề ở v1.0 | Vì sao sai | Đã sửa ở v1.1 |
|---|---|---|---|
| 1 | **Trừ slippage hai lần trong PnL paper** | `entry_price`/`exit_price` đã bị dịch giá bất lợi do slippage, nhưng `cost_pct = (fees_usd + slippage_usd + funding_usd)/notional` lại trừ slippage thêm lần nữa. Ngoài ra không thể tính lại độ nhạy slippage từ giá đã gồm slippage. | Lưu riêng `entry_ref_price`/`exit_ref_price` (giá thô) và `entry_price`/`exit_price` (giá hiệu dụng đã gồm slippage). `cost_pct` chỉ còn phí + funding; `slippage_usd` chỉ để audit. Công thức PnL mới ở §7.2 và §15.2. |
| 2 | **Outcome bị nhiễm dữ liệu trước tín hiệu** | Công thức dùng `high[t..t+120]` / `low` của **chính nến kích hoạt t**. Nến tín hiệu chỉ biết khi đóng cửa; high/low của nó xảy ra trước tín hiệu. Một cây wick trước khi tín hiệu có thể tạo `did_up`/`peak` giả, thậm chí gắn nhãn `XA`/`VUA_LEN_VUA_XA` sai. | Outcome chỉ dùng các nến `t+1..t+120` (close_time trong `(trigger_time, trigger_time+120']`). `peak_at`/`trough_at` là close_time; trough chỉ xét các nến **sau** nến đỉnh (không giả định low sau high trong cùng nến 1m). |
| 3 | **Lẫn `open_time` và thời điểm tín hiệu (off-by-one)** | `trigger_time` là open_time nến kích hoạt, nhưng tín hiệu chỉ có ở close (`open+60s`). `leg_duration_min = (t − leg_start_at)/60s` thiếu 1 phút; timeout 120' tính từ open nến làm trade bị cắt sớm 1 phút; `ret_k`/horizon lệch nến. | Quy ước: `trigger_time = open_time[t] + 60_000` (close time). `leg_start_at` là open_time của nến nền; `leg_duration_min = (trigger_time − leg_start_at)/60000`. Mọi mốc `opened_at`, `peak_at`, `trough_at`, `closed_at` là close time. |
| 4 | **Sai market cap với hợp đồng hệ số 1000/1M** | Giá futures của `1000PEPEUSDT` là giá của **1000 PEPE** (mark ≈ 0.0039), còn spot PEPE ≈ 0.00000391. Nhân `circulating_supply × mark_price` thổi phồng mcap ~1000 lần (≈ $1.6T thay vì ≈ $1.6B). Cắt tiền tố `1000/1000000` mù mò còn làm sai `1INCH`, `0G`, `2Z`, `4`. | Bảng `coin_mapping` có `contract_multiplier`; ưu tiên giá spot/Alpha, fallback `mark / multiplier`; đối chiếu tỷ lệ giá spot/futures ≈ hệ số. Chỉ áp dụng hệ số cho danh sách prefix đã biết, không cắt số mù mò. |
| 5 | **Funding giả định mọi coin 4h, tính trên notional entry** | Khảo sát Binance `fundingInfo` ngày 26/12/2026: 405 mã 4h, 103 mã 8h, 4 mã 1h (512/517 mã có trong `fundingInfo`). Funding còn tính trên mark notional tại settlement, không phải notional entry; dấu tiền cần rõ. | Dùng `nextFundingTime (T)` từ WS + `fundingIntervalHours` từ `/fapi/v1/fundingInfo`; mặc định 8h nếu thiếu. `funding_usd = Σ qty × mark(t_f) × rate(t_f)` (dương = short nhận), lưu `funding_events`; `pnl_net = gross − fee + funding` (có dấu). |
| 6 | **B ARMED không được giữ HOT** | Tầng HOT chỉ gồm "có tín hiệu trong 30 phút" hoặc "paper trade OPEN"; B có thể ARMED tới 90 phút nên bị rớt xuống COLD 60s, bỏ lỡ nến xác nhận xả và trễ stop/TP. | HOT gồm `ARMED` và `OPEN` tới khi đóng/EXPIRED; thêm `B_CONFIRM_MAX_LAG_SEC=30`. Symbol còn trade/outcome PENDING được tiếp tục poll dù rời universe. |
| 7 | **Leg lookback lệch 1 nến / nhánh chết** | Cửa sổ ghi `t-240..t` (241 nến) nhưng backfill chỉ 240 nến; `leg_start_at` "không tìm thấy → t−240m" **không bao giờ xảy ra** vì chính nến tạo `base_low` luôn thỏa `low ≤ base_low×1.02`. So sánh `leg_start_at > last_signal_time` giữa open_time và close_time cũng lệch 1 phút. | Cửa sổ đúng 240 nến gồm nến tín hiệu `[t−239..t]`; backfill `limit=241` rồi bỏ nến đang chạy; bỏ nhánh fallback; so sánh `leg_start_at >= last_signal_time` (nền mở đúng lúc đóng signal trước là hợp lệ). |
| 8 | **Cooldown dùng `now` thay vì `trigger_time`** | `now − last_signal_time >= 120'` phụ thuộc độ trễ phát hiện/restart, làm kết quả không tất định. | Cooldown tính giữa hai `trigger_time`; `last_signal_time` là trigger_time của signal gần nhất đã lưu (kể cả signal bị suppress alert). |

## 2. Lỗi logic vận hành / dữ liệu thực tế

| # | Vấn đề | Đã sửa |
|---|---|---|
| 9 | **Global cap 20 alert/giờ "ưu tiên score cao" là bất khả thi** khi gửi ngay: không thể biết score của signal tương lai để chừa slot. | Cap theo thứ tự thời gian; signal vượt cap vẫn lưu + chạy paper/outcome với `alert_status=SUPPRESSED_CAP`. "Ưu tiên score" chỉ áp dụng cho backlog đang chờ trong outbox. Thêm `expires_at`/`TG_ALERT_TTL_SEC=600` để không gửi tin pump quá hạn. |
| 10 | **Reconcile sau restart có thể tạo tín hiệu/entry hồi tố** (look-ahead): nến lỡ giờ mới xử lý nhưng vẫn vào lệnh tại close cũ. | `SIG_MAX_LATENCY_SEC=120` cho signal mới; backfill **không bao giờ** phát signal; OPEN được replay để đóng trade cũ; B ARMED lỡ nến xác nhận quá `B_CONFIRM_MAX_LAG_SEC=30` → `EXPIRED/MISSED_DATA`, không retro-entry. |
| 11 | **`ALERT_UNKNOWN_MCAP` / OI proxy vô dụng** vì coin unknown không nằm trong universe → không được poll → không thể có signal. | Tách 2 pool: `CORE` (mcap 1–500M) và `UNKNOWN_WATCH` (tùy chọn, OI notional 300k–30M + qv24, chỉ bật khi `USE_OI_PROXY_FOR_UNKNOWN=true`); vẫn giữ `market_cap_usd=NULL` và cờ `mcap_unknown`. |
| 12 | **Universe gồm cả index perp** và không nhất quán ticker 60s vs 5 phút | Thêm `underlyingType=COIN`; khảo sát live 26/12/2026: 517 cặp = 515 COIN + 2 INDEX (`BTCDOMUSDT`, `ALLUSDT`). Thống nhất `universe_refresh` 60s (ticker weight 40, đã kiểm chứng header Binance). |
| 13 | **Hysteresis không có trạng thái rõ** | Định nghĩa 1 "lần" = 1 vòng `universe_refresh` 60s dùng mcap cache/qv24; lưu `hysteresis_count` trong `symbols`; loại sau 2 lần liên tiếp ngoài biên rộng (mcap <0.8M hoặc >600M, qv24 <0.8×min). |
| 14 | **Ước tính rate limit không khớp thực tế** | Con số cũ 250 COLD + 100 WARM + 30 HOT = 380 coin trong khi universe chỉ 250–300; không tính account sync vào ngân sách; gần như không còn dự phòng (1070/1100). Sửa: ví dụ 300 coin → ~840 weight/phút, chừa ≥100 weight dự phòng; account dùng chung RateLimiter; scheduler giới hạn slot WARM/HOT, không hạ tầng ARMED/OPEN. Khảo sát header: `ticker/24hr` weight 40, `klines limit=3` weight 1, `klines limit=241` weight 2. |
| 15 | **HTTP 418 dừng cố định 2–5 phút** | Có thể khiến IP bị ban kéo dài nếu spam lại. Sửa: ưu tiên `Retry-After`; nếu không có thì backoff 2 → 5 → 15 → 30 phút, không thử sớm. |
| 16 | **Paper max open = 5** mâu thuẫn "mỗi tín hiệu chạy song song A và B", làm mẫu bị thiên lệch. | Mặc định `PAPER_MAX_OPEN_PER_STRATEGY=0` (không giới hạn). Nếu đặt >0 thì signal vượt cap không tạo trade và được báo cáo riêng, không trộn vào thống kê. |
| 17 | **Thống kê không định nghĩa mẫu số cho EXPIRED** | Win rate nếu tính cả EXPIRED sẽ bị bóp méo. Sửa: win rate/expectancy/PF/DD chỉ tính trade `CLOSED`; báo cáo thêm **fill rate của B** và expectancy theo mỗi signal. |
| 18 | **Tiêu chí kết luận "≥100 trade hoặc tối thiểu 3 tuần"** | Tự mâu thuẫn với nguyên tắc "không đánh giá edge trên vài chục lệnh". Sửa: tối thiểu 3–4 tuần **VÀ** ≥100 A closed **VÀ** ≥30 B closed; chưa đủ thì kéo dài, chỉ báo cáo sơ bộ. |
| 19 | **Fixture hồi quy hard-code tín hiệu tại giờ bắt đầu bơm** (09:30, 16:45, 17:30, 22:00, 17:30) | Các giờ đó là lúc bắt đầu cú đẩy (bảng 2.1); tín hiệu chỉ có sau khi đủ 5 phút tăng ≥4%, vol ≥10×, taker ≥65% — không thể xuất hiện trước/đầu cú đẩy. | Fixture ghi nhận `trigger_time` thực tế (close time) từ dữ liệu, assert nằm sau giờ bắt đầu đẩy; không hard-code giờ. |
| 20 | **"30'–2h" bị hiểu như cận dưới leg** | Luật không có điều kiện leg ≥30'; RECALL 23' vẫn phải bắt. | Ghi rõ "30'–2h" là khung quan sát pha bơm→xả, không phải cận dưới của leg; chỉ chặn leg >120'. |
| 21 | **Outbox không có ràng buộc idempotency thực sự** | "Kiểm tra trước khi gửi" có race khi restart; thiếu backoff/cột hạn. | `notifications.dedupe_key UNIQUE`, enqueue cùng transaction với signal/trade; `next_attempt_at`, `expires_at`; status `EXPIRED`. |
| 22 | **Đơn vị % vs tỷ lệ bị trộn** | `chg_5m` dùng 0.04, cột `_pct` lại là %; `funding_rate −0.02 = −2%` gây nhầm với funding Binance thường 0.0001. | Quy ước rõ ở §3.2: tính toán dùng tỷ lệ thập phân; config theo % người đọc; cột DB `_pct` = điểm phần trăm; `leg_gain_pct` cũng là điểm phần trăm; score clamp 0..100; chặn chia 0 khi `base_qv_1m=0`/`qv_5m=0`. |
| 23 | **Score âm với coin không đủ điều kiện / vol <1×** | `log10(vol_ratio)` âm và `chg_5m` âm làm score âm, sort web sai. | Clamp từng thành phần và toàn score về 0..100. |
| 24 | **Funding/My Account không tính vào rate limit** | Request GET tài khoản cũng tiêu weight IP; cộng thêm có thể vượt cap 1100 khi bật module. | Mọi request `fapi` (kể cả account) đi qua cùng RateLimiter, trừ vào ngân sách; reserve 100 weight/phút. |

## 3. Lỗi nhỏ / nhất quán tài liệu

- `TELEGRAM_CHAT_ID` vs `ALERT_CHAT_ID` → thống nhất `TELEGRAM_CHAT_ID`.
- `MIN_SCORE_TO_ALERT` vs `SIG_MIN_SCORE_TO_ALERT`; `MAX_ALERTS_PER_HOUR` vs `SIG_MAX_ALERTS_PER_HOUR` → thống nhất prefix `SIG_`.
- `/healthz` vs `/api/healthz` → thống nhất `/api/healthz`; healthz được miễn Basic Auth để Docker healthcheck gọi được (trước đây compose gọi không auth nhưng tài liệu ghi "miễn nếu cần").
- `sql/init.sql` vs cây thư mục `sql/001_schema.sql` → thống nhất `001_schema.sql`.
- Backup ghi file `.sql.gz` nhưng thiếu pipe `gzip` và mật khẩu `mysqldump` → sửa lệnh mẫu, dump riêng bảng nhỏ bắt buộc.
- Nhiều bảng Markdown bị vỡ cột do dấu `|` trong `|chg_15m|`, `interval=1m|5m`, `dim=...|...` → đổi sang `abs(...)`, dấu phẩy.
- `token_info_cache` chỉ lưu meta nên restart khi BAPI lỗi không map lại được → lưu thêm payload/snapshot.
- `job_runs` thiếu khóa chính → thêm `PRIMARY KEY (job)`.
- MFE/MAE có thể âm nếu giá chưa vượt entry → clamp ≥0.

## 4. Giới hạn cần biết (không phải lỗi sửa được bằng code)

- **Nền mới ở mức giá cao hơn sau signal** chưa được coi là leg mới cho tới khi đáy cũ trượt khỏi cửa sổ 240 nến (hoặc giá quay lại gần đáy cũ). Đây là hệ quả bảo thủ của `base_low` 240 nến; đã ghi chú trong §5.2 và §14.2, không hạ cooldown/ngưỡng để "sửa".
- **Paper A lạc quan về giá vào**: entry tại close nến tín hiệu dù alert đến sau vài giây; đã giữ slippage và ghi chú, là cận trên.
- **BAPI Binance web không có SLA**; đã giữ cache, cờ `mcap_stale`, `unknown_mcap`, map tay.
- **Funding mặc định 8h khi thiếu `fundingInfo`**; thực tế đa số symbol 4h/8h, số ít 1h; luôn ưu tiên `T` của WS.
- **Không có orderbook/L2, không mô phỏng độ sâu, thanh lý, spread thật** — giữ nguyên giới hạn của kế hoạch gốc.

## 5. Kết luận

Không phát hiện mâu thuẫn với triết lý lõi. Các sửa đổi tập trung vào: đúng mốc thời gian nến, không look-ahead, không double-count chi phí, đúng đơn vị market cap/funding theo dữ liệu Binance thực tế, chống trùng/alert rác, và định nghĩa thống kê/nghiệm thu rõ ràng. Bản v1.1 đã cập nhật đồng bộ trong `docs/ke-hoach-pump-short-radar.md`.

---

## 6. Cập nhật v1.2 — 30/12/2026 (rate limit, PRL, enrichment đa sàn & AI)

**Quyết định đã chốt (không đổi triết lý lõi):**
1. **Rate limit:** giữ tổng ≤1.100 weight/phút nhưng chia rõ **production scheduled 700 + reserve 100 + ad-hoc/backfill 300** (tổng = 1.100). Reserve chỉ dùng retry/reconcile/account burst; ad-hoc dừng job mới khi production+reserve >70% tổng (770/phút). Lý do: con số cũ ~840–1.070 vừa không khớp phân bổ mới, vừa có thể ăn hết dư địa; tách 3 ngăn giúp poll định kỳ không bao giờ chạm reserve.
2. **429/418 dùng chung `api_state`:** cả 429 và 418 đều ghi `blocked_until` vào DB (max với giá trị cũ), mọi process/script đọc trước mỗi request, fail-closed nếu DB không đọc được. 418 ưu tiên `retry-after`; thiếu/sai fallback 2→5→15→30 phút; tái phạm trong 24h nhân đôi (cap 60 phút); sau ban chạy 50% trong 10 phút (`ramp_until` lưu DB); **cấm gọi `fapi` kể cả `/time` khi ban**, nên P0 connectivity phải chuyển qua Gateway/respect blocked. Không lách ban bằng proxy/endpoint.
3. **Một cửa REST:** mọi request `fapi` (app, retry, account, backfill, `tools/scan.py`, notebook) qua Gateway; header `X-MBX-USED-WEIGHT-1M` lấy `max` với weight nội bộ; ad-hoc có advisory lock chống chạy song song, `ADHOC_MAX_WEIGHT_PER_RUN=600` → run ≥2 phút.
4. **PRLUSDT (30/12/2026):** cú bơm/xả có `taker_buy_5m = 0.64 < 0.65` nên **không alert theo đúng luật**; quyết định **giữ nguyên ngưỡng 0.65, không mở luồng cảnh báo riêng/không hạ chuẩn ngay**; chạy đủ mẫu rồi mới cân nhắc nới dần nếu dữ liệu chứng minh. Bổ sung bảng `signal_near_misses` (chỉ quan sát, không signal/alert/paper/outcome) để có dữ liệu đánh giá sau 3–4 tuần.
5. **Enrichment đa sàn & AI sau tín hiệu (§16):** alert/tín hiệu/universe/outcome/paper vẫn **100% Binance**. Với **chỉ coin đã đạt điều kiện/có signal**, gọi API đa sàn/DEX/aggregator (đề xuất chính: CoinPaprika `/v1/coins/{id}/markets` cho cơ cấu volume theo sàn; DexScreener cho DEX liquidity; tùy chọn CoinGecko/CMC/CryptoCompare — lưu ý CoinGecko tickers có thể cần gói Analyst, CMC market-pairs có thể cần gói cao hơn, kiểm tra tại thời điểm code) để lưu snapshot nguồn/thời điểm/stale và tính risk metrics tất định (Binance share, top-1 venue, HHI, DEX liquidity, turnover, price divergence). AI dùng **OpenCode Go hiện có** (`AI_PROVIDER=opencode-go`, `AI_BASE_URL=https://opencode.ai/inference/go`, `AI_MODEL=deepseek-v4.1-flash`, `AI_API_KEY` = key `opencode-go` `oc_sk_...`; `.env` local đã bật `ENABLE_AI_ANALYSIS=true`; `.env.example` để trống key/false), gọi `{AI_BASE_URL}/openai/v1/chat/completions` với `Authorization`, `x-opencode-session` stable, `User-Agent` riêng → JSON schema, lưu model/prompt_version/input_hash, fail-open, giới hạn `AI_MAX_CALLS_PER_DAY=100`, không sửa alert/paper/outcome. Mapping ticker ưu tiên contract/chain; ambiguous/unmatched → không bịa số. Phase **P6** trong `docs/task.md`.

**Trạng thái tài liệu:** `docs/ke-hoach-pump-short-radar.md` nâng lên **v1.2**; `docs/task.md` cập nhật P1-A0…A6, P2-B7, P3-C8, P4, P6, phụ lục; `agents.md` cập nhật bất biến/rate limit/enrichment/anti-pattern. **Đã cập nhật `.env.example`/`.env`/`app/config.py`** cho 8 biến AI/OpenCode Go (`ENABLE_AI_ANALYSIS`, `AI_PROVIDER`, `AI_BASE_URL`, `AI_MODEL`, `AI_API_KEY`, `AI_TIMEOUT_SEC`, `AI_MAX_CALLS_PER_DAY`, `AI_PROMPT_VERSION`); `.env` local chứa key thật (không commit/log) và **đã kiểm tra 30/12/2026**: `/v1/usage` 200, `/v1/models` 200 (có `deepseek-v4.1-flash`), `/openai/v1/chat/completions` 200 trả JSON hợp lệ. Các biến **rate-limit/enrichment** còn lại chưa thêm — task P1-A0/P6-02 khi bắt đầu code phần tương ứng.
