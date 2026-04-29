CREATE EXTENSION IF NOT EXISTS timescaledb CASCADE;

-- 02_create_execution_audit.sql — TimescaleDB execution audit tables
--
-- Two hypertables: orders and fills, matching schemas/orders.fbs and fills.fbs.
-- ALL prices are BIGINT (× 10^8). No FLOAT/DOUBLE/NUMERIC anywhere.
-- Includes queue_position_estimate and actual_fill_delay_ns per spec.

CREATE SCHEMA IF NOT EXISTS kronos;

-- ═══════════════════════════════════════════════════════════════════
-- Orders table (from orders.fbs)
-- ═══════════════════════════════════════════════════════════════════
CREATE TABLE IF NOT EXISTS kronos.orders (
    -- Core fields from orders.fbs
    order_id              BIGINT          NOT NULL,
    client_order_id       TEXT,
    instrument_id         INTEGER         NOT NULL,
    exchange              TEXT            NOT NULL,
    symbol                TEXT            NOT NULL,
    side                  SMALLINT        NOT NULL,          -- 0=Buy, 1=Sell (matches common.fbs Side)
    order_type            SMALLINT        NOT NULL,          -- matches common.fbs OrderType
    time_in_force         SMALLINT        NOT NULL,          -- matches common.fbs TimeInForce
    price                 BIGINT          NOT NULL,          -- × 10^8
    quantity              BIGINT          NOT NULL,          -- × 10^8
    stop_price            BIGINT          NOT NULL DEFAULT 0,-- × 10^8
    strategy_id           INTEGER         NOT NULL,
    schema_version        SMALLINT        NOT NULL DEFAULT 1,

    -- Timestamps
    sent_ts               TIMESTAMPTZ     NOT NULL,          -- hypertable dimension

    -- Execution-aware fields (spec additions)
    queue_position_estimate INTEGER,
    actual_fill_delay_ns    BIGINT,

    PRIMARY KEY (order_id, sent_ts)
);

SELECT create_hypertable(
    'kronos.orders',
    'sent_ts',
    if_not_exists => TRUE,
    migrate_data  => TRUE
);

CREATE INDEX IF NOT EXISTS idx_orders_instrument
    ON kronos.orders (instrument_id, sent_ts DESC);

CREATE INDEX IF NOT EXISTS idx_orders_strategy
    ON kronos.orders (strategy_id, sent_ts DESC);


-- ═══════════════════════════════════════════════════════════════════
-- Fills table (from fills.fbs)
-- ═══════════════════════════════════════════════════════════════════
CREATE TABLE IF NOT EXISTS kronos.fills (
    -- Core fields from fills.fbs
    fill_id               BIGINT          NOT NULL,
    order_id              BIGINT          NOT NULL,
    exchange_order_id     TEXT,
    instrument_id         INTEGER         NOT NULL,
    side                  SMALLINT        NOT NULL,          -- 0=Buy, 1=Sell
    fill_price            BIGINT          NOT NULL,          -- × 10^8
    fill_quantity         BIGINT          NOT NULL,          -- × 10^8
    remaining_quantity    BIGINT          NOT NULL,          -- × 10^8
    commission            BIGINT          NOT NULL DEFAULT 0,-- × 10^8
    is_maker              BOOLEAN         NOT NULL DEFAULT FALSE,
    strategy_id           INTEGER         NOT NULL,
    schema_version        SMALLINT        NOT NULL DEFAULT 1,

    -- Timestamps
    exchange_ts           TIMESTAMPTZ     NOT NULL,          -- exchange fill timestamp
    receive_ts            TIMESTAMPTZ     NOT NULL,          -- local receive timestamp
    sent_ts               TIMESTAMPTZ     NOT NULL,          -- hypertable dimension

    PRIMARY KEY (fill_id, sent_ts)
);

SELECT create_hypertable(
    'kronos.fills',
    'sent_ts',
    if_not_exists => TRUE,
    migrate_data  => TRUE
);

CREATE INDEX IF NOT EXISTS idx_fills_order
    ON kronos.fills (order_id, sent_ts DESC);

CREATE INDEX IF NOT EXISTS idx_fills_instrument
    ON kronos.fills (instrument_id, sent_ts DESC);

CREATE INDEX IF NOT EXISTS idx_fills_strategy
    ON kronos.fills (strategy_id, sent_ts DESC);
