# Kronos — Security Guide

This document covers the security-critical configuration and operational
procedures for the Kronos trading system.

---

## 1. Required Environment Variables

The system uses the `${VAR:?error}` pattern in `docker-compose.yml` to **refuse
to start** if any required credential is missing. Copy the example file and
set real values before launching:

```bash
cp infra/docker/.env.example infra/docker/.env
# Edit .env with production credentials
```

| Variable | Required | Description |
|---|---|---|
| `KRONOS_CH_PASSWORD` | **Yes** | ClickHouse password. Used by the ClickHouse server and the tick ingestor. |
| `KRONOS_REDIS_PASSWORD` | **Yes** | Redis `requirepass` value. Used by all services that connect to Redis, including the kill switch scripts. |
| `KRONOS_PG_PASSWORD` | **Yes** | PostgreSQL/TimescaleDB password for the `kronos` user. |
| `KRONOS_ENV` | No | Environment label (`development`, `staging`, `production`). Default: `development`. |
| `KRONOS_LOG_LEVEL` | No | Log verbosity (`DEBUG`, `INFO`, `WARNING`, `ERROR`). Default: `INFO`. |
| `KRONOS_CH_DATABASE` | No | ClickHouse database name. Default: `kronos`. |
| `KRONOS_CH_USER` | No | ClickHouse user. Default: `default`. |
| `KRONOS_CH_HTTP_PORT` | No | Host-mapped ClickHouse HTTP port. Default: `8123`. |
| `KRONOS_CH_NATIVE_PORT` | No | Host-mapped ClickHouse native port. Default: `9000`. |
| `KRONOS_PG_DATABASE` | No | PostgreSQL database name. Default: `kronos`. |
| `KRONOS_PG_USER` | No | PostgreSQL user. Default: `kronos`. |
| `KRONOS_PG_PORT` | No | Host-mapped PostgreSQL port. Default: `5432`. |
| `KRONOS_REDIS_HOST` | No | Redis hostname (for scripts outside Docker). Default: `127.0.0.1`. |
| `KRONOS_REDIS_PORT` | No | Host-mapped Redis port. Default: `6379`. |
| `KRONOS_SHM_NAME` | No | POSIX shared memory segment name. Default: `kronos_tick_ring`. |
| `KRONOS_RING_CAPACITY` | No | SPSC ring buffer slot count. Default: `1048576`. |
| `KRONOS_BATCH_SIZE` | No | Ingestor batch size. Default: `10000`. |
| `KRONOS_FLUSH_INTERVAL_S` | No | Ingestor flush interval in seconds. Default: `0.1`. |

> **Never commit `.env` to version control.** The `.env.example` file contains
> placeholder values only.

---

## 2. Kill Switch Protocol

The kill switch is the primary emergency mechanism for halting all new order
submissions from the Kronos C++ execution kernel.

### How to trigger

```bash
./scripts/kill_switch.sh
```

This sets the Redis key `kronos:kill_switch` to `1` with **no expiry**. The key
persists until a human explicitly clears it.

### How to clear (resume trading)

```bash
./scripts/clear_kill_switch.sh
```

The script prompts the operator:

```
WARNING: This will re-enable live trading. Type CONFIRM to proceed:
```

Only the exact input `CONFIRM` will clear the key. The operator's username
(`$USER`) and a UTC timestamp are logged to Redis and printed to stdout for
audit trail purposes.

### What it does

- Sets `kronos:kill_switch = 1` in Redis.
- The C++ `PreTradeRiskChecker` background thread **polls this key every 1 ms**
  and updates an `atomic<bool>`.
- All new order submissions are blocked immediately (within 1–2 ms of the SET).

### What it does NOT do

- **It does not cancel open orders already sent to the exchange.** The operator
  must cancel those manually via the exchange's API or UI.
- It does not shut down the C++ kernel process itself — the kernel continues
  running but refuses to send new orders.

---

## 3. Shared Memory Security

The shared memory region (`/dev/shm/kronos_*`) is created with permissions
**`0660`** (owner + group read/write only). This prevents other processes on
the machine from reading live trading positions and open order state.

### Unix group requirement

Both the C++ kernel and the Python research/ingestor processes must run under
the same Unix group: **`kronos_trading`**.

```bash
# Create the group (once per machine)
sudo groupadd kronos_trading

# Add users to the group
sudo usermod -aG kronos_trading <cpp_service_user>
sudo usermod -aG kronos_trading <python_service_user>

# Verify
groups <username>
```

If the processes do not share the `kronos_trading` group, `shm_open()` will
fail with `EACCES` and the kernel will call `std::terminate()`.

---

## 4. Production Deployment Security Checklist

Before deploying Kronos to a production environment, verify every item:

- [ ] All `KRONOS_*` env vars set to non-default values (no `change_me_before_production`)
- [ ] Redis requires a password (`requirepass` set in redis.conf / via `--requirepass` flag)
- [ ] ClickHouse has a dedicated user (not `default`) with a strong password
- [ ] PostgreSQL/TimescaleDB has a dedicated user with a strong password
- [ ] Shared memory group is `kronos_trading` with only authorized users
- [ ] `shm_open()` permissions verified as `0660` (not `0666`)
- [ ] Kill switch tested end-to-end:
  - [ ] Trigger via `./scripts/kill_switch.sh` → verify orders stop within 2 ms
  - [ ] Clear via `./scripts/clear_kill_switch.sh` → verify `CONFIRM` is required
  - [ ] Verify audit log entries in Redis (`kronos:alerts:kill_switch`)
- [ ] `.env` file is **not** committed to version control
- [ ] Network segmentation: Redis, ClickHouse, and PostgreSQL ports are not exposed to the public internet
- [ ] TLS configured for all database connections in production
