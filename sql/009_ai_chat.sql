-- 009: AI Chat tổng quát (P6) — session, message, tool call audit
CREATE TABLE IF NOT EXISTS ai_chat_sessions (
  id                    BIGINT AUTO_INCREMENT PRIMARY KEY,
  title                 VARCHAR(255) NOT NULL,
  model                 VARCHAR(64) NULL,
  system_prompt_version VARCHAR(32) NULL,
  summary               TEXT NULL,
  created_at            BIGINT NOT NULL,
  updated_at            BIGINT NOT NULL,
  KEY idx_chat_sessions_updated (updated_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS ai_chat_messages (
  id          BIGINT AUTO_INCREMENT PRIMARY KEY,
  session_id  BIGINT NOT NULL,
  role        VARCHAR(16) NOT NULL,
  content     MEDIUMTEXT NULL,
  tool_calls  JSON NULL,
  citations   JSON NULL,
  model       VARCHAR(64) NULL,
  tokens_in   INT NULL,
  tokens_out  INT NULL,
  cost_usd    DOUBLE NULL,
  created_at  BIGINT NOT NULL,
  KEY idx_chat_messages_session (session_id, id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS ai_chat_tool_calls (
  id              BIGINT AUTO_INCREMENT PRIMARY KEY,
  session_id      BIGINT NULL,
  message_id      BIGINT NULL,
  tool_name       VARCHAR(64) NOT NULL,
  args            JSON NULL,
  result_summary  TEXT NULL,
  duration_ms     INT NULL,
  ok              TINYINT NOT NULL DEFAULT 1,
  error           TEXT NULL,
  created_at      BIGINT NOT NULL,
  KEY idx_chat_tool_session (session_id, id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
