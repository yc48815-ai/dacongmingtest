CREATE DATABASE IF NOT EXISTS invest_workflow
  DEFAULT CHARACTER SET utf8mb4
  DEFAULT COLLATE utf8mb4_0900_ai_ci;

USE invest_workflow;

CREATE TABLE IF NOT EXISTS latency_samples (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  ts DATETIME(3) NOT NULL,
  target VARCHAR(64) NOT NULL,
  ms INT UNSIGNED NULL,
  status VARCHAR(32) NOT NULL,
  error TEXT NULL,
  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  KEY idx_latency_target_ts (target, ts),
  KEY idx_latency_ts (ts)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS events (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  external_id VARCHAR(128) NOT NULL,
  source VARCHAR(32) NOT NULL,
  name VARCHAR(255) NOT NULL,
  start_time DATETIME NULL,
  sport VARCHAR(64) NULL,
  raw_json JSON NULL,
  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uq_events_source_external (source, external_id),
  KEY idx_events_start_time (start_time)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS markets (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  external_id VARCHAR(128) NOT NULL,
  event_id BIGINT UNSIGNED NULL,
  source VARCHAR(32) NOT NULL,
  question VARCHAR(512) NULL,
  rules_text TEXT NULL,
  raw_json JSON NULL,
  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uq_markets_source_external (source, external_id),
  KEY idx_markets_event_id (event_id),
  CONSTRAINT fk_markets_event_id FOREIGN KEY (event_id) REFERENCES events(id)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS orderbook_snapshots (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  market_id BIGINT UNSIGNED NOT NULL,
  source VARCHAR(32) NOT NULL,
  ts DATETIME(3) NOT NULL,
  bids_json JSON NULL,
  asks_json JSON NULL,
  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  KEY idx_orderbook_market_ts (market_id, ts),
  KEY idx_orderbook_source_ts (source, ts),
  CONSTRAINT fk_orderbook_market_id FOREIGN KEY (market_id) REFERENCES markets(id)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS quotes (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  market_id BIGINT UNSIGNED NOT NULL,
  ts DATETIME(3) NOT NULL,
  best_bid DECIMAL(18,8) NULL,
  best_ask DECIMAL(18,8) NULL,
  mid DECIMAL(18,8) NULL,
  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  KEY idx_quotes_market_ts (market_id, ts),
  CONSTRAINT fk_quotes_market_id FOREIGN KEY (market_id) REFERENCES markets(id)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS market_liveness (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  market_id BIGINT UNSIGNED NOT NULL,
  source VARCHAR(32) NOT NULL,
  ts DATETIME(3) NOT NULL,
  is_suspended TINYINT(1) NOT NULL DEFAULT 0,
  suspension_reason VARCHAR(255) NULL,
  resume_ts DATETIME(3) NULL,
  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  KEY idx_market_liveness_market_ts (market_id, ts),
  KEY idx_market_liveness_source_ts (source, ts),
  CONSTRAINT fk_market_liveness_market_id FOREIGN KEY (market_id) REFERENCES markets(id)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS match_candidates (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  poly_market_id BIGINT UNSIGNED NOT NULL,
  pinnacle_market_id BIGINT UNSIGNED NOT NULL,
  score DECIMAL(8,4) NULL,
  mapping_method VARCHAR(32) NOT NULL,
  mapping_confidence DECIMAL(5,4) NULL,
  status VARCHAR(16) NOT NULL,
  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uq_match_pair (poly_market_id, pinnacle_market_id),
  KEY idx_match_status_confidence (status, mapping_confidence),
  CONSTRAINT fk_match_poly_market_id FOREIGN KEY (poly_market_id) REFERENCES markets(id),
  CONSTRAINT fk_match_pinnacle_market_id FOREIGN KEY (pinnacle_market_id) REFERENCES markets(id)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS rule_tags (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  market_id BIGINT UNSIGNED NOT NULL,
  source VARCHAR(32) NOT NULL,
  ot_included TINYINT(1) NULL,
  void_rules TEXT NULL,
  confidence DECIMAL(5,4) NULL,
  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uq_rule_tags_market_source (market_id, source),
  KEY idx_rule_tags_market_id (market_id),
  CONSTRAINT fk_rule_tags_market_id FOREIGN KEY (market_id) REFERENCES markets(id)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS paper_trades (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  ts_open DATETIME(3) NOT NULL,
  match_candidate_id BIGINT UNSIGNED NULL,
  poly_vwap DECIMAL(18,8) NULL,
  pinnacle_equiv DECIMAL(18,8) NULL,
  fees DECIMAL(18,8) NULL,
  edge_model VARCHAR(64) NULL,
  scenario VARCHAR(8) NOT NULL,
  is_tradeable TINYINT(1) NOT NULL DEFAULT 1,
  not_tradeable_reason VARCHAR(128) NULL,
  settlement_pnl DECIMAL(18,8) NULL,
  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  KEY idx_paper_trades_ts_open (ts_open),
  KEY idx_paper_trades_scenario (scenario),
  CONSTRAINT fk_paper_trades_match_candidate_id FOREIGN KEY (match_candidate_id) REFERENCES match_candidates(id)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS source_clock_skew (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  ts DATETIME(3) NOT NULL,
  source VARCHAR(32) NOT NULL,
  endpoint VARCHAR(255) NOT NULL,
  server_time_raw VARCHAR(128) NULL,
  clock_skew_ms BIGINT NULL,
  raw_json JSON NULL,
  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  KEY idx_clock_skew_source_ts (source, ts)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS app_kv_state (
  state_key VARCHAR(128) NOT NULL,
  state_value JSON NOT NULL,
  updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (state_key)
) ENGINE=InnoDB;

