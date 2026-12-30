# Pump-Short Radar

Hệ thống radar nội bộ theo dõi Binance USDⓈ-M Perpetual: lọc coin vốn hóa nhỏ (1M–500M USD), phát hiện cú bơm giá ngắn (leg ≤120 phút) trên nến 1m đã đóng, báo Telegram và **paper short** song song 2 chiến lược A (vào ngay) / B (chờ xả xác nhận). **Paper only — không đặt lệnh thật.**

## Tài liệu

- `docs/ke-hoach-pump-short-radar.md` — kế hoạch kỹ thuật v1.2 (nguồn chuẩn logic; cập nhật 30/12/2026: rate limit/retry, PRL, enrichment đa sàn & AI).
- `docs/review-ke-hoach-pump-short-radar.md` — báo cáo review v1.0 → v1.1 và cập nhật v1.2.
- `docs/task.md` — checklist thực thi theo phase P0–P6 (test, kết quả, ghi chú; P6 enrichment sau v1).
- `agents.md` — nguyên tắc coding & nguyên lý mã nguồn bắt buộc.

## Trạng thái

- **P0 (khung hạ tầng, cấu hình & nền tảng): hoàn thành** — FastAPI + MySQL 8.4 qua Docker Compose, schema 11 bảng + migration `002_api_state`, `003_contract_address_len`, config env + DB override/hot-reload, HTTP Basic Auth, JSON log redact, health/metrics, kiểm tra kết nối Binance REST/WS + Telegram.
- **P1 (universe, market cap, WS, rate limit, poller 1m): code hoàn thành 30/12/2026 — smoke OK, gate soak 24h đang tiếp tục** — Gateway RateLimiter 700/100/300 + `api_state`, universe CORE/UNKNOWN_WATCH + token info/mcap/hysteresis, WS mark price, fundingInfo, poller 3 tầng + backfill, `/api/symbols`, `/api/live`; test 96 passed, 1 skipped. Docker app+mysql đang chạy để tiếp tục soak.
- **P2 (indicators, signal engine, Telegram outbox, dashboard/signals UI, WS live): code hoàn thành 30/12/2026 — test + Playwright OK** — indicators/leg/score, signal engine cooldown/cap/flags/near-miss, Telegram outbox HTML; `/api/live` mở rộng, `/ws/live`, `/api/signals`, `/api/klines`; dashboard + signals responsive với Lightweight Charts vendor thật.
- **P3 (outcome 120', paper A/B, stats/API, Paper/Stats/Settings/Signals UI, daily digest, My Account read-only tắt mặc định): code hoàn thành 30/12/2026 — test + Playwright + multi-agent OK** — `outcome_evaluator`/`paper_engine`/`daily_digest`/`account_sync` đã nối main; migrations `005_paper_skips`, `006_funding_quotes`; 171 passed, 1 skipped; còn nợ fixture real 5 cú (0 tín hiệu strict từ nến lấy được), soak rút mạng 2' để P4.
- **P4 (hardening, backup/restore, bảo mật, observability, dọn code): code hoàn thành 30/12/2026 — test + backup/restore thật OK; soak 48–72h/24h log/rút mạng 2' thật chưa chạy** — `ops/backup.sh` + `ops/restore.md` (restore thử DB tạm đủ 20 bảng), `housekeeping` retention klines/near-miss/external + `job_runs`, `SystemHealthMonitor` (WS stale/queue kẹt/429-418/BAPI >24h, Telegram SYSTEM tùy chọn), healthz jobs/tasks, metrics mở rộng, security headers + throttle/log auth fail; xem `docs/task.md` P4. **P5 và soak dài để giai đoạn tiếp**.
- **P6 (enrichment đa sàn + AI brief + AI Chat tổng quát): code hoàn thành 30/12/2026 — test + Playwright live + multi-agent review OK; P6-10 đánh giá sau 3–4 tuần để P5** — migrations `007_notification_system`, `008_external_context`, `009_ai_chat`, `010_notification_analysis`; `external_data.py` CoinPaprika/DexScreener limiter riêng/cache/stale/mapping contract; `analysis.py` risk metrics tất định + AI brief OpenCode Go + follow-up `ANALYSIS`; `ai_chat.py` + trang `/chat` free-form không rule nội dung, đọc DB read-only/web/market/nến qua Gateway, SSE + tool loop; tổng `pytest -q` **210 passed, 1 skipped**; lưu ý `.env` local bật `ENABLE_AI_CHAT=true` (example mặc định false) và cần bot Telegram không bị block để nhận alert. Xem `docs/task.md` P6-01→P6-16. — hardening/soak 48–72h, backup/restore, nghiệm thu v1 và chạy paper 3–4 tuần theo `docs/task.md`. **P6 (enrichment đa sàn + AI sau tín hiệu)** chưa bắt đầu, làm sau v1 hoặc song song P4 (migration dự kiến `007_external_context.sql`).
- Lưu ý v1.2: tài liệu đã cập nhật bộ tham số rate-limit/enrichment mới; **8 biến AI/OpenCode Go đã được thêm vào `.env.example`/`.env`/`app/config.py`** (`.env` local bật `ENABLE_AI_ANALYSIS=true` + key `opencode-go` hiện có — không commit/log); các biến rate-limit/enrichment còn lại sẽ đồng bộ ở P1-A0/P6-02. Không tự ý gọi REST Binance ngoài Gateway; xem kế hoạch §4.5/§4.8. Không gọi provider ngoài cho tín hiệu/alert; external/AI chỉ là enrichment §16, AI mặc định dùng OpenCode Go (`AI_BASE_URL=https://opencode.ai/inference/go`, `AI_MODEL=deepseek-v4.1-flash`); key `opencode-go` trong `.env` đã kiểm tra 30/12/2026: `/v1/usage`, `/v1/models`, `/openai/v1/chat/completions` đều 200 (không in key). Lưu ý model trả thêm `reasoning_content`: parser chỉ lấy `message.content`, đặt `max_tokens` ≥600 và coi content rỗng/parse fail là `FAILED`.
- Lưu ý WS: Binance USDⓈ-M đã tách WS theo route `/public`, `/market`, `/private` (từ 2026-04-23); mặc định `BINANCE_WS_BASE_URL=wss://fstream.binance.com/market` để nhận `!markPrice@arr@1s`. Xem chi tiết trong `docs/task.md` mục P0.

## Quick start

```bash
cp .env.example .env
# Sửa MYSQL_PASSWORD, MYSQL_ROOT_PASSWORD, WEB_PASSWORD, TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID...
docker compose up -d --build
docker compose logs -f app
# Mở http://localhost:8080 (HTTP Basic Auth; /api/healthz miễn auth)
# Kiểm tra kết nối Binance REST/WS + Telegram (không in token):
python -m app.services.connectivity
# Hoặc qua API (cần Basic Auth):
curl -u "$WEB_USERNAME:$WEB_PASSWORD" http://localhost:8080/api/connectivity
```

Yêu cầu: Docker + Compose plugin, VPS/Linux truy cập được Binance API/WS. Không cần API key Binance cho radar; key read-only chỉ là tùy chọn cho module My Account (`ENABLE_PRIVATE_ACCOUNT=false` mặc định).

## Cấu trúc chính

```
app/
  main.py, config.py, db.py, models.py
  binance/   rest.py, ws.py, ratelimit.py, guard.py
  services/  universe.py, token_info.py, poller.py, indicators.py, signals.py,
             outcomes.py, paper.py, telegram.py, stats.py, account.py, housekeeping.py,
             external_data.py, analysis.py
  api/       routes.py, ui_ws.py
  tools/     scan.py
  web/       templates/, static/
  tests/
sql/001_schema.sql (+ migration 002/003 khi làm P1/P6)
ops/backup.sh, ops/restore.md
docs/
```

## Bảo mật

- Không commit `.env` / secret / backup; file `.env.example` chỉ chứa placeholder.
- **Đổi toàn bộ mật khẩu mẫu (`change_me_*`) trong `.env` trước khi deploy** (kể cả `MYSQL_PASSWORD`, `MYSQL_ROOT_PASSWORD`, `WEB_PASSWORD`). Nếu MySQL đã khởi tạo với mật khẩu mẫu, phải đổi mật khẩu trong DB hoặc khởi tạo lại volume `mysql_data`.
- Nếu log/terminal từng hiển thị bot token Telegram, revoke/rotate token qua @BotFather (`/revoke`) và cập nhật `TELEGRAM_BOT_TOKEN`.
- Không mở cổng MySQL ra ngoài; `docker compose config` chỉ publish app `8080`, MySQL chỉ trong network nội bộ.
- Trên VPS: `chmod 600 .env`, firewall chỉ mở 22/80/443/8080 theo nhu cầu, đặt web sau VPN/Tailscale hoặc reverse proxy HTTPS (Caddy/Nginx) — không expose HTTP Basic trần ra Internet.
- Mọi request ghi `/api/*` (POST/PUT/PATCH/DELETE) ngoài Basic auth phải có header `X-Radar-Request: web` (chống CSRF); WS dùng token HMAC ngắn hạn cấp qua `/api/ws-token`.
- Backup hằng ngày 03:00 VN bằng `ops/backup.sh` (dump bảng nghiệp vụ nhỏ trừ `klines_1m`, gzip, giữ 7 bản small/2 full, không đưa mật khẩu vào argv/log) + cron trong `ops/restore.md`; đã test restore vào DB tạm.
- Không dùng API key có quyền giao dịch/rút tiền.

> Miễn trừ: tài liệu và hệ thống chỉ phục vụ nghiên cứu/đo lường, không phải lời khuyên đầu tư.
