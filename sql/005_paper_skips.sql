-- 005: ghi nhận signal bị bỏ qua khi chạm cap PAPER_MAX_OPEN_PER_STRATEGY (báo cáo riêng, không trộn win rate)
CREATE TABLE IF NOT EXISTS paper_skips (
  id          BIGINT AUTO_INCREMENT PRIMARY KEY,
  signal_id   BIGINT NOT NULL,
  strategy    ENUM('A_IMMEDIATE','B_CONFIRM') NOT NULL,
  reason      VARCHAR(64) NOT NULL,
  created_at  BIGINT NOT NULL,
  UNIQUE KEY uq_skip_sig_strategy (signal_id, strategy),
  KEY idx_skip_created (created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
