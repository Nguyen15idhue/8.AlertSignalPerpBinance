-- 008: enrichment đa sàn (P6) — asset map, snapshot theo signal/provider, AI brief
CREATE TABLE IF NOT EXISTS external_asset_map (
  base_asset       VARCHAR(24) NOT NULL,
  provider         VARCHAR(24) NOT NULL,
  external_id      VARCHAR(128) NULL,
  provider_symbol  VARCHAR(64) NULL,
  chain_id         VARCHAR(32) NULL,
  contract_address VARCHAR(128) NULL,
  match_status     ENUM('matched','ambiguous','unmatched') NOT NULL,
  confidence       DOUBLE NULL,
  updated_at       BIGINT NOT NULL,
  PRIMARY KEY (base_asset, provider)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS external_snapshot (
  id            BIGINT AUTO_INCREMENT PRIMARY KEY,
  signal_id     BIGINT NOT NULL,
  symbol        VARCHAR(24) NOT NULL,
  base_asset    VARCHAR(24) NOT NULL,
  fetched_at    BIGINT NOT NULL,
  provider      VARCHAR(24) NOT NULL,
  match_status  VARCHAR(16) NOT NULL,
  summary       JSON NULL,
  venues        JSON NULL,
  dex_pools     JSON NULL,
  risk_metrics  JSON NULL,
  missing_data  JSON NULL,
  raw           JSON NULL,
  UNIQUE KEY uq_ext_signal_provider (signal_id, provider),
  KEY idx_ext_base_time (base_asset, fetched_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS signal_analysis (
  signal_id      BIGINT PRIMARY KEY,
  created_at     BIGINT NOT NULL,
  provider       VARCHAR(24) NULL,
  model          VARCHAR(64) NULL,
  prompt_version VARCHAR(24) NULL,
  input_hash     VARCHAR(64) NULL,
  risk_level     ENUM('LOW','MEDIUM','HIGH','UNKNOWN') NULL,
  risk_score     DOUBLE NULL,
  summary        TEXT NULL,
  reasons        JSON NULL,
  missing_data   JSON NULL,
  raw            JSON NULL,
  status         ENUM('DONE','FAILED','SKIPPED') NOT NULL,
  latency_ms     INT NULL,
  cost_usd       DOUBLE NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
