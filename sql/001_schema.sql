-- Pump-Short Radar — schema MySQL 8.4 (P0)
-- Quy ước: mọi timestamp là BIGINT epoch milliseconds UTC.
-- Khởi tạo tự động bởi docker-entrypoint-initdb.d (mount ./sql).

SET NAMES utf8mb4;
SET time_zone = '+00:00';

-- 1) Danh mục coin & market cap
CREATE TABLE IF NOT EXISTS symbols (
  symbol                 VARCHAR(24) PRIMARY KEY,
  base_asset             VARCHAR(24) NOT NULL,
  status                 VARCHAR(16) NOT NULL DEFAULT 'TRADING',
  price_precision        TINYINT NULL,
  qty_precision          TINYINT NULL,
  onboard_date           BIGINT NULL,
  token_source           VARCHAR(16) NULL,           -- alpha|spot|manual|unknown
  token_ref              VARCHAR(80) NULL,           -- alphaId/tokenId hoặc base spot
  chain_id               VARCHAR(32) NULL,
  contract_address       VARCHAR(80) NULL,
  market_cap_usd         DOUBLE NULL,
  circulating_supply     DOUBLE NULL,
  manual_mcap_usd        DOUBLE NULL,
  mcap_source            VARCHAR(24) NULL,           -- binance_alpha|binance_spot|manual|oi_proxy|unknown
  mcap_price_source      VARCHAR(24) NULL,           -- spot|alpha|mark_fallback|manual
  mcap_stale             TINYINT(1) NOT NULL DEFAULT 0,
  mcap_updated_at        BIGINT NULL,
  qv24_usd               DOUBLE NULL,
  price_change_24h_pct   DOUBLE NULL,
  last_price             DOUBLE NULL,
  in_universe            TINYINT(1) NOT NULL DEFAULT 0, -- 1 nếu thuộc CORE hoặc UNKNOWN_WATCH đang poll
  universe_reason        VARCHAR(32) NULL,           -- core|unknown_watch|out_of_range|unknown
  hysteresis_count       TINYINT NOT NULL DEFAULT 0, -- số vòng liên tiếp rơi ra biên rộng
  updated_at             BIGINT NOT NULL,
  INDEX idx_universe (in_universe),
  INDEX idx_mcap (market_cap_usd)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- 2) Nến 1m (dữ liệu gốc, retention 45–60 ngày)
CREATE TABLE IF NOT EXISTS klines_1m (
  symbol            VARCHAR(24) NOT NULL,
  open_time         BIGINT NOT NULL,                 -- epoch ms UTC (open time)
  open              DOUBLE NOT NULL,
  high              DOUBLE NOT NULL,
  low               DOUBLE NOT NULL,
  close             DOUBLE NOT NULL,
  volume_base       DOUBLE NOT NULL,
  quote_volume      DOUBLE NOT NULL,
  trades            INT NOT NULL,
  taker_buy_base    DOUBLE NOT NULL,
  taker_buy_quote   DOUBLE NOT NULL,
  PRIMARY KEY (symbol, open_time),
  KEY idx_open_time (open_time)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- 3) Tín hiệu PUMP + outcome 120 phút
CREATE TABLE IF NOT EXISTS signals (
  id                       BIGINT AUTO_INCREMENT PRIMARY KEY,
  symbol                   VARCHAR(24) NOT NULL,
  trigger_time             BIGINT NOT NULL,          -- CLOSE time nến kích hoạt = open_time + 60.000
  detected_at              BIGINT NOT NULL,          -- thời điểm hệ thống phát hiện (ms)
  trigger_price            DOUBLE NOT NULL,          -- close nến kích hoạt
  leg_start_at             BIGINT NULL,              -- open_time nến nền muộn nhất trong 240 nến
  leg_duration_min         INT NULL,                 -- (trigger_time − leg_start_at)/60.000; ≤120
  base_low                 DOUBLE NULL,              -- đáy thấp nhất cửa sổ 240 nến (gồm nến tín hiệu)
  leg_gain_pct             DOUBLE NULL,              -- điểm %: (close/base_low − 1)*100
  chg_1m_pct               DOUBLE NULL,              -- các cột *_pct: điểm phần trăm (4.25 = +4.25%)
  chg_5m_pct               DOUBLE NOT NULL,
  chg_15m_pct              DOUBLE NULL,
  chg_1h_pct               DOUBLE NULL,
  qv_5m                    DOUBLE NOT NULL,
  vol_ratio_5m             DOUBLE NOT NULL,
  taker_buy_1m             DOUBLE NULL,              -- tỷ lệ thập phân 0..1
  taker_buy_5m             DOUBLE NOT NULL,
  score                    DOUBLE NOT NULL,
  market_cap_usd           DOUBLE NULL,
  qv24_usd                 DOUBLE NULL,
  funding_rate             DOUBLE NULL,              -- tỷ lệ thập phân, -0.002 = -0.2%
  basis_pct                DOUBLE NULL,              -- điểm phần trăm
  flags                    JSON NULL,
  alert_status             ENUM('NONE','QUEUED','SENT','SUPPRESSED_CAP','SUPPRESSED_STALE','FAILED') NOT NULL DEFAULT 'NONE',
  -- outcome (chỉ dùng nến sau nến kích hoạt t+1..t+120)
  outcome_status           ENUM('PENDING','DONE','INCOMPLETE') NOT NULL DEFAULT 'PENDING',
  peak_price               DOUBLE NULL,
  peak_at                  BIGINT NULL,              -- close_time nến đạt peak đầu tiên
  peak_pct                 DOUBLE NULL,              -- max_up_pct, điểm %
  trough_price             DOUBLE NULL,
  trough_at                BIGINT NULL,
  max_dd_from_peak_pct     DOUBLE NULL,
  trough_vs_trigger_pct    DOUBLE NULL,
  time_to_peak_min         INT NULL,
  time_to_trough_min       INT NULL,
  pump_duration_min        INT NULL,
  dump_duration_min        INT NULL,
  ret_5m_pct               DOUBLE NULL,
  ret_15m_pct              DOUBLE NULL,
  ret_30m_pct              DOUBLE NULL,
  ret_60m_pct              DOUBLE NULL,
  ret_120m_pct             DOUBLE NULL,
  label                    ENUM('XA','BAY_TIEP','VUA_LEN_VUA_XA','DI_NGANG') NULL,
  outcome_evaluated_at     BIGINT NULL,
  UNIQUE KEY uq_sym_trigger (symbol, trigger_time),
  KEY idx_detected (detected_at),
  KEY idx_label (label),
  KEY idx_outcome_status (outcome_status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- 4) Paper trades (A_IMMEDIATE & B_CONFIRM)
CREATE TABLE IF NOT EXISTS paper_trades (
  id                   BIGINT AUTO_INCREMENT PRIMARY KEY,
  signal_id            BIGINT NOT NULL,
  strategy             ENUM('A_IMMEDIATE','B_CONFIRM') NOT NULL,
  symbol               VARCHAR(24) NOT NULL,
  status               ENUM('ARMED','OPEN','CLOSED','EXPIRED','CANCELLED') NOT NULL,
  armed_until          BIGINT NULL,                  -- B: trigger_time + 90' (close time)
  confirmed_at         BIGINT NULL,                  -- B: close_time nến xác nhận
  opened_at            BIGINT NULL,                  -- close_time nến entry (A = trigger_time)
  entry_ref_price      DOUBLE NULL,                  -- giá thị trường thô
  entry_price          DOUBLE NULL,                  -- giá khớp hiệu dụng = entry_ref * (1 − slippage)
  stop_price           DOUBLE NULL,
  tp_price             DOUBLE NULL,                  -- entry_price * 0.95
  expires_at           BIGINT NULL,                  -- min(opened_at + 60', trigger_time + 120')
  peak_ref_price       DOUBLE NULL,                  -- B: đỉnh tham chiếu
  notional_usd         DOUBLE NOT NULL DEFAULT 100,
  fees_usd             DOUBLE NOT NULL DEFAULT 0,
  slippage_usd         DOUBLE NOT NULL DEFAULT 0,    -- chỉ audit; đã nằm trong entry/exit price
  funding_usd          DOUBLE NOT NULL DEFAULT 0,    -- dòng tiền có dấu: dương = short nhận
  funding_events       JSON NULL,
  closed_at            BIGINT NULL,
  exit_ref_price       DOUBLE NULL,
  exit_price           DOUBLE NULL,                  -- giá khớp hiệu dụng = exit_ref * (1 + slippage)
  exit_reason          ENUM('TP','SL','TIME') NULL,
  pnl_pct_gross        DOUBLE NULL,
  pnl_pct_net          DOUBLE NULL,
  pnl_usd              DOUBLE NULL,
  mfe_pct              DOUBLE NULL,
  mae_pct              DOUBLE NULL,
  last_processed_bar   BIGINT NULL,
  meta                 JSON NULL,
  UNIQUE KEY uq_sig_strategy (signal_id, strategy),
  KEY idx_status (status),
  KEY idx_symbol_status (symbol, status),
  KEY idx_opened (opened_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- 5) Outbox thông báo Telegram
CREATE TABLE IF NOT EXISTS notifications (
  id               BIGINT AUTO_INCREMENT PRIMARY KEY,
  dedupe_key       VARCHAR(96) NOT NULL,
  kind             ENUM('PUMP','DUMP_CONFIRM','PAPER','OUTCOME','DAILY','TEST') NOT NULL,
  signal_id        BIGINT NULL,
  chat_id          VARCHAR(64) NOT NULL,
  text             TEXT NOT NULL,
  status           ENUM('PENDING','SENT','FAILED','EXPIRED') NOT NULL DEFAULT 'PENDING',
  attempts         TINYINT NOT NULL DEFAULT 0,
  next_attempt_at  BIGINT NULL,
  expires_at       BIGINT NULL,
  created_at       BIGINT NOT NULL,
  sent_at          BIGINT NULL,
  error            TEXT NULL,
  UNIQUE KEY uq_dedupe (dedupe_key),
  KEY idx_status (status, next_attempt_at, created_at),
  KEY idx_signal (signal_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- 6) Bảng phụ
CREATE TABLE IF NOT EXISTS app_settings (
  k           VARCHAR(64) PRIMARY KEY,
  v           JSON NOT NULL,
  updated_at  BIGINT NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS collector_state (
  symbol                 VARCHAR(24) PRIMARY KEY,
  tier                   ENUM('COLD','WARM','HOT') NOT NULL DEFAULT 'COLD',
  last_closed_open_time  BIGINT NULL,
  last_poll_at           BIGINT NULL,
  backfill_done          TINYINT(1) NOT NULL DEFAULT 0,
  note                   VARCHAR(255) NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS coin_mapping (
  base_asset           VARCHAR(24) PRIMARY KEY,
  normalized_base      VARCHAR(24) NULL,
  token_source         ENUM('alpha','spot','manual') NOT NULL,
  token_ref            VARCHAR(80) NULL,
  chain_id             VARCHAR(32) NULL,
  contract_address     VARCHAR(80) NULL,
  contract_multiplier  DOUBLE NOT NULL DEFAULT 1,
  note                 VARCHAR(255) NULL,
  updated_at           BIGINT NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS token_info_cache (
  source        ENUM('alpha_list','asset_products') PRIMARY KEY,
  fetched_at    BIGINT NULL,
  ok            TINYINT(1) NOT NULL DEFAULT 0,
  error         TEXT NULL,
  payload       JSON NULL,
  payload_meta  JSON NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS job_runs (
  job         VARCHAR(32) PRIMARY KEY,
  last_ok_at  BIGINT NULL,
  last_error  TEXT NULL,
  meta        JSON NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- Tùy chọn: chỉ dùng khi bật My Account với API key read-only
CREATE TABLE IF NOT EXISTS my_trades (
  trade_id      BIGINT PRIMARY KEY,
  symbol        VARCHAR(24) NOT NULL,
  side          VARCHAR(8) NULL,
  price         DOUBLE NULL,
  qty           DOUBLE NULL,
  quote_qty     DOUBLE NULL,
  realized_pnl  DOUBLE NULL,
  commission    DOUBLE NULL,
  time          BIGINT NULL,
  order_id      BIGINT NULL,
  `raw`         JSON NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
