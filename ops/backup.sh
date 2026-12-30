#!/bin/sh
# Backup MySQL Pump-Short Radar: mặc định dump các bảng nghiệp vụ nhỏ (bỏ klines_1m),
# tùy chọn BACKUP_INCLUDE_KLINES=1 để dump toàn bộ DB. Không đưa mật khẩu vào argv/ps/log.
set -eu
umask 077

ROOT_DIR=$(CDPATH= cd -- "$(dirname "$0")/.." && pwd)
BACKUP_DIR=${BACKUP_DIR:-"$ROOT_DIR/backups"}
KEEP=${BACKUP_KEEP:-7}
FULL_KEEP=${BACKUP_FULL_KEEP:-2}
STAMP=$(date -u +%Y%m%d_%H%M%S)

mkdir -p "$BACKUP_DIR"
chmod 700 "$BACKUP_DIR" 2>/dev/null || true
cd "$ROOT_DIR"

dump_db() {
  # $1 = ignore_klines (1 = bỏ klines_1m); ghi SQL thô ra stdout, không pipe gzip
  # để giữ đúng exit code của mysqldump (tránh file gzip rỗng vẫn pass).
  if [ "$1" = "1" ]; then
    docker compose exec -T mysql sh -c \
      'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mysqldump -uroot --single-transaction --quick --routines --triggers --set-gtid-purged=OFF --default-character-set=utf8mb4 --ignore-table="$MYSQL_DATABASE.klines_1m" "$MYSQL_DATABASE"'
  else
    docker compose exec -T mysql sh -c \
      'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mysqldump -uroot --single-transaction --quick --routines --triggers --set-gtid-purged=OFF --default-character-set=utf8mb4 "$MYSQL_DATABASE"'
  fi
}

write_backup() {
  # $1 = kind (small|full), $2 = ignore_klines
  kind="$1"
  ignore="$2"
  target="$BACKUP_DIR/pumpshort_${kind}_${STAMP}.sql.gz"
  raw="$target.sql.tmp"
  tmp="$target.tmp"
  dump_db "$ignore" > "$raw"
  if [ ! -s "$raw" ] || ! grep -q "CREATE TABLE" "$raw"; then
    rm -f "$raw"
    echo "LỖI: backup ${kind} rỗng hoặc không có CREATE TABLE." >&2
    exit 1
  fi
  gzip -9 -c "$raw" > "$tmp"
  rm -f "$raw"
  if [ ! -s "$tmp" ] || ! gzip -t "$tmp" 2>/dev/null; then
    rm -f "$tmp"
    echo "LỖI: backup ${kind} gzip không hợp lệ." >&2
    exit 1
  fi
  mv "$tmp" "$target"
  chmod 600 "$target" 2>/dev/null || true
  size=$(($(wc -c < "$target")))
  echo "Đã backup ${kind}: ${target} (${size} bytes)"
}

write_backup small 1

if [ "${BACKUP_INCLUDE_KLINES:-0}" = "1" ]; then
  write_backup full 0
  for old in $(ls -1t "$BACKUP_DIR"/pumpshort_full_*.sql.gz 2>/dev/null | tail -n +$((FULL_KEEP + 1))); do
    rm -f "$old"
  done
fi

# Giữ KEEP bản small mới nhất; xóa bản cũ hơn.
for old in $(ls -1t "$BACKUP_DIR"/pumpshort_small_*.sql.gz 2>/dev/null | tail -n +$((KEEP + 1))); do
  rm -f "$old"
done
