CREATE EXTENSION IF NOT EXISTS timescaledb CASCADE;

-- 03_create_bi_temporal.sql — TimescaleDB bi-temporal records table
--
-- Generic bi-temporal backing store for point-in-time queries.
-- valid_from/valid_to track business time (when the fact was true).
-- recorded_at tracks system time (when the fact was recorded).
-- Queries always filter recorded_at <= as_of_date to prevent lookahead.

CREATE SCHEMA IF NOT EXISTS kronos;

CREATE TABLE IF NOT EXISTS kronos.bi_temporal_records (
    entity_type     TEXT            NOT NULL,
    entity_id       TEXT            NOT NULL,
    valid_from      TIMESTAMPTZ     NOT NULL,
    valid_to        TIMESTAMPTZ,                             -- NULL = currently valid
    recorded_at     TIMESTAMPTZ     NOT NULL DEFAULT NOW(),
    payload         JSONB           NOT NULL DEFAULT '{}'
);

-- Primary query pattern: "what did we know about entity X as of date Y?"
-- Index supports efficient lookups by (entity_type, entity_id) with
-- recorded_at DESC to find the most recent recorded version.
CREATE INDEX IF NOT EXISTS idx_bi_temporal_entity_recorded
    ON kronos.bi_temporal_records (entity_type, entity_id, recorded_at DESC);

-- Secondary index for range scans on valid_from.
CREATE INDEX IF NOT EXISTS idx_bi_temporal_valid_range
    ON kronos.bi_temporal_records (entity_type, valid_from, valid_to);
