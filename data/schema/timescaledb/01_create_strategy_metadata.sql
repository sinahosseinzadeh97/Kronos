CREATE EXTENSION IF NOT EXISTS timescaledb CASCADE;

-- 01_create_strategy_metadata.sql — TimescaleDB strategies table
--
-- Hypertable on created_at for time-series queries over strategy lifecycle.
-- Status is constrained to the valid lifecycle states.

CREATE SCHEMA IF NOT EXISTS kronos;

CREATE TABLE IF NOT EXISTS kronos.strategies (
    strategy_id     UUID            NOT NULL,
    name            TEXT            NOT NULL,
    version         TEXT            NOT NULL,
    parameters      JSONB           NOT NULL DEFAULT '{}',
    status          TEXT            NOT NULL DEFAULT 'RESEARCH'
                    CHECK (status IN ('RESEARCH', 'VALIDATION', 'LIVE', 'RETIRED')),
    created_at      TIMESTAMPTZ     NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ     NOT NULL DEFAULT NOW(),
    PRIMARY KEY (strategy_id, created_at)
);

-- Convert to hypertable partitioned on created_at.
-- if_not_exists prevents errors on re-run.
SELECT create_hypertable(
    'kronos.strategies',
    'created_at',
    if_not_exists => TRUE,
    migrate_data  => TRUE
);

-- Index for fast lookups by status.
CREATE INDEX IF NOT EXISTS idx_strategies_status
    ON kronos.strategies (status, created_at DESC);
