# Pump-Short Radar

Hệ thống radar nội bộ theo dõi Binance USDⓈ-M Perpetual: lọc coin vốn hóa nhỏ (1M–500M USD), phát hiện cú bơm giá ngắn (leg ≤120 phút) trên nến 1m đã đóng, báo Telegram và **paper short** song song 2 chiến lược A (vào ngay) / B (chờ xả xác nhận). **Paper only — không đặt lệnh thật.**

## Tài liệu

- `docs/ke-hoach-pump-short-radar.md` — kế hoạch kỹ thuật v1.1 (nguồn chuẩn logic).
- `docs/review-ke-hoach-pump-short-radar.md` — báo cáo review v1.0 → v1.1.
- `docs/task.md` — checklist thực thi theo phase P0–P5 (test, kết quả, ghi chú).
- `agents.md` — nguyên tắc coding & nguyên lý mã nguồn bắt buộc.

## Trạng thái

Khung dự án đã có sẵn file; các file trong `app/`, `sql/`, `ops/` hiện là placeholder rỗng để triển khai theo `docs/task.md`.

## Quick start (sau khi hoàn thành code)

```bash
cp .env.example .env
# Sửa MYSQL_PASSWORD, MYSQL_ROOT_PASSWORD, WEB_PASSWORD, TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID...
docker compose up -d --build
docker compose logs -f app
# Mở http://localhost:8080 (HTTP Basic Auth; /api/healthz miễn auth)
```

Yêu cầu: Docker + Compose plugin, VPS/Linux truy cập được Binance API/WS. Không cần API key Binance cho radar; key read-only chỉ là tùy chọn cho module My Account (`ENABLE_PRIVATE_ACCOUNT=false` mặc định).

## Cấu trúc chính

```
app/
  main.py, config.py, db.py, models.py
  binance/   rest.py, ws.py, ratelimit.py
  services/  universe.py, token_info.py, poller.py, indicators.py, signals.py,
             outcomes.py, paper.py, telegram.py, stats.py, account.py, housekeeping.py
  api/       routes.py, ui_ws.py
  web/       templates/, static/
  tests/
sql/001_schema.sql
ops/backup.sh, ops/restore.md
docs/
```

## Bảo mật

- Không commit `.env` / secret / backup.
- Đổi toàn bộ mật khẩu mẫu trong `.env` trước khi deploy.
- Không mở cổng MySQL ra ngoài; web nên đặt sau VPN/Tailscale/HTTPS.
- Không dùng API key có quyền giao dịch/rút tiền.

> Miễn trừ: tài liệu và hệ thống chỉ phục vụ nghiên cứu/đo lường, không phải lời khuyên đầu tư.
