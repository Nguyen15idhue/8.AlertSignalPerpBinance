-- 004: near-miss quan sát (v1.2) — chỉ ghi nhận, không tạo signal/alert/paper/outcome
CREATE TABLE IF NOT EXISTS signal_near_misses (
  id               BIGINT AUTO_INCREMENT PRIMARY KEY,
  symbol           VARCHAR(24) NOT NULL,
  bar_open_time    BIGINT NOT NULL,
  trigger_time     BIGINT NOT NULL,
  score            DOUBLE NULL,
  failed_conditions JSON NULL,
  metrics          JSON NULL,
  created_at       BIGINT NOT NULL,
  UNIQUE KEY uq_nm (symbol, bar_open_time),
  KEY idx_nm_time (trigger_time)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
