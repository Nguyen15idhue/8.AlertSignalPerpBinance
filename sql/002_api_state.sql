-- 002: trạng thái rate limit dùng chung mọi process/script (v1.2)
-- Chạy một lần trên DB đã khởi tạo bằng 001_schema.sql.
CREATE TABLE IF NOT EXISTS api_state (
  k          VARCHAR(64) PRIMARY KEY,
  v          JSON NOT NULL,
  updated_at BIGINT NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
