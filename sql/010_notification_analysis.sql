-- 010: thêm kind ANALYSIS cho tin follow-up phân tích tham khảo sau PUMP (P6-08)
ALTER TABLE notifications
  MODIFY COLUMN kind ENUM('PUMP','DUMP_CONFIRM','PAPER','OUTCOME','DAILY','TEST','SYSTEM','ANALYSIS') NOT NULL;
