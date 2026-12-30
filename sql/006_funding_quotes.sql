-- 006: snapshot mark/funding để tính funding chính xác sau restart (P3-B)
CREATE TABLE IF NOT EXISTS funding_quotes (
  symbol        VARCHAR(24) NOT NULL,
  ts_ms         BIGINT NOT NULL,
  mark_price    DOUBLE NOT NULL,
  funding_rate  DOUBLE NOT NULL,
  PRIMARY KEY (symbol, ts_ms)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
