-- 007: thêm kind SYSTEM cho cảnh báo vận hành (WS stale, queue kẹt, 429/418, BAPI cache cũ)
ALTER TABLE notifications
  MODIFY COLUMN kind ENUM('PUMP','DUMP_CONFIRM','PAPER','OUTCOME','DAILY','TEST','SYSTEM') NOT NULL;
