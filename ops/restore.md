# Backup & Restore — Pump-Short Radar

## 1. Backup định kỳ (hằng ngày)

- Script: `ops/backup.sh` (chạy từ thư mục repo hoặc đường dẫn tuyệt đối).
- Mặc định dump **các bảng nghiệp vụ nhỏ** (mọi bảng trừ `klines_1m`): `symbols`, `signals`, `signal_near_misses`, `paper_trades`, `paper_skips`, `funding_quotes`, `notifications`, `app_settings`, `api_state`, `collector_state`, `coin_mapping`, `token_info_cache`, `job_runs`, `my_trades`, các bảng enrichment/AI (`external_asset_map`, `external_snapshot`, `signal_analysis`) và AI Chat (`ai_chat_*`) khi có.
- Tùy chọn dump cả `klines_1m`: `BACKUP_INCLUDE_KLINES=1 ops/backup.sh`.
- File nén UTF-8 `.sql.gz`, lưu tại `backups/` (đã gitignore), quyền 600, giữ **7 bản small** và **2 bản full** gần nhất.
- **Không đưa mật khẩu vào argv/ps/log**: script dùng `MYSQL_PWD="$MYSQL_ROOT_PASSWORD"` *bên trong container* qua `sh -c`; log chỉ in đường dẫn và kích thước file.

### Crontab gợi ý — 03:00 giờ VN hằng ngày
Chọn một trong hai cách tùy cron hỗ trợ `CRON_TZ`:
```cron
CRON_TZ=Asia/Ho_Chi_Minh
0 3 * * * cd /opt/pump-short-radar && ./ops/backup.sh >> backups/backup.log 2>&1
```
Hoặc host chạy UTC (03:00 VN = 20:00 UTC hôm trước):
```cron
0 20 * * * cd /opt/pump-short-radar && ./ops/backup.sh >> backups/backup.log 2>&1
```
Kiểm tra file hằng tuần: `ls -lh backups/ | tail -n 10` và thử `gzip -t backups/pumpshort_small_*.sql.gz`.
Khuyến nghị copy `backups/` ra ổ/USB hoặc object storage nội bộ khác máy để tránh mất cùng VPS.

## 2. Restore vào DB mới (quy trình đã test)

Ví dụ restore file `backups/pumpshort_small_YYYYMMDD_HHMMSS.sql.gz` vào database tạm `pumpshort_restore_test`:

```bash
# 1) Tạo DB mới (rỗng)
docker compose exec -T mysql sh -c 'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mysql -uroot -e "CREATE DATABASE IF NOT EXISTS pumpshort_restore_test CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci;"'

# 2) Giải nén và nạp dump (không đưa mật khẩu vào argv)
gzip -dc backups/pumpshort_small_YYYYMMDD_HHMMSS.sql.gz | \
  docker compose exec -T mysql sh -c 'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mysql -uroot --default-character-set=utf8mb4 pumpshort_restore_test'

# 3) Kiểm tra bảng & dữ liệu khôi phục
docker compose exec -T mysql sh -c 'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mysql -uroot pumpshort_restore_test -e "SHOW TABLES; SELECT COUNT(*) signals FROM signals; SELECT COUNT(*) paper_trades FROM paper_trades; SELECT COUNT(*) symbols FROM symbols; SELECT COUNT(*) app_settings FROM app_settings;"'

# 4) Dọn DB tạm sau khi kiểm tra
docker compose exec -T mysql sh -c 'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mysql -uroot -e "DROP DATABASE pumpshort_restore_test;"'
```

### Restore thật vào DB production (khi cần)
1. Dừng app: `docker compose stop app` (tránh ghi dữ liệu trong lúc restore).
2. Backup hiện tại trước khi restore (nếu DB còn chạy được).
3. Restore vào DB chính `pumpshort` (dump đã chứa `DROP TABLE/CREATE TABLE`; nên restore vào DB mới rồi đổi tên, hoặc chấp nhận thay toàn bộ DB sau khi xác nhận file backup tốt).
4. Chạy lại app: `docker compose start app`, kiểm tra `/api/healthz`, `/metrics`, mở web kiểm tra Signals/Paper/Stats/Settings.
5. `klines_1m` không nằm trong bản small: poller/backfill sẽ tự bù lại nến đã đóng; nếu cần lịch sử nến ngay thì restore thêm bản full (`BACKUP_INCLUDE_KLINES=1`).

## 3. Kiểm tra đã làm ngày 30/12/2026
- Chạy `ops/backup.sh` trên Docker MySQL thật: tạo file small `.sql.gz`, `gzip -t` hợp lệ.
- Restore file đó vào `pumpshort_restore_test`, xác nhận đủ bảng và số dòng các bảng nghiệp vụ (`symbols`, `signals`, `paper_trades`, `app_settings`, `signal_near_misses`, ...) khớp DB nguồn; sau đó drop DB tạm.
