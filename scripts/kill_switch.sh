#!/usr/bin/env bash
# kill_switch.sh — Kronos emergency kill switch.
#
# Sets Redis key 'kronos:kill_switch' = 1.
# The PreTradeRiskChecker background thread polls this key every 1 ms
# and updates an atomic<bool>. All new orders are blocked immediately.
#
# DESIGN: This script works even if the C++ kernel process is DOWN.
# It writes directly to Redis. The kernel polls Redis on restart.
#
# USAGE:
#   ./scripts/kill_switch.sh [--redis-host HOST] [--redis-port PORT]
#   Must complete in < 100 ms from execution.
#
# EXIT CODES:
#   0 = Kill switch set successfully
#   1 = Redis unavailable (check connection)

set -euo pipefail

# ---------------------------------------------------------------------------
# Defaults (override via environment or flags)
# ---------------------------------------------------------------------------
REDIS_HOST="${KRONOS_REDIS_HOST:-127.0.0.1}"
REDIS_PORT="${KRONOS_REDIS_PORT:-6379}"
REDIS_PASSWORD="${KRONOS_REDIS_PASSWORD:-}"
KILL_SWITCH_KEY="kronos:kill_switch"
ALERT_KEY="kronos:alerts:kill_switch"

# ---------------------------------------------------------------------------
# Parse flags
# ---------------------------------------------------------------------------
while [[ $# -gt 0 ]]; do
    case "$1" in
        --redis-host) REDIS_HOST="$2"; shift 2 ;;
        --redis-port) REDIS_PORT="$2"; shift 2 ;;
        --password)   REDIS_PASSWORD="$2"; shift 2 ;;
        *) echo "Unknown flag: $1" >&2; exit 1 ;;
    esac
done

# ---------------------------------------------------------------------------
# Build redis-cli auth args
# ---------------------------------------------------------------------------
REDIS_ARGS=(-h "$REDIS_HOST" -p "$REDIS_PORT")
if [[ -n "$REDIS_PASSWORD" ]]; then
    REDIS_ARGS+=(-a "$REDIS_PASSWORD")
fi

# ---------------------------------------------------------------------------
# Timestamp
# ---------------------------------------------------------------------------
TIMESTAMP=$(date -u +"%Y-%m-%dT%H:%M:%S.%3NZ")
OPERATOR="${USER:-unknown}"
HOSTNAME_STR=$(hostname -s 2>/dev/null || echo "unknown")

echo ""
echo "╔══════════════════════════════════════════════════════════════╗"
echo "║          KRONOS EMERGENCY KILL SWITCH ACTIVATION            ║"
echo "╚══════════════════════════════════════════════════════════════╝"
echo ""
echo "  Timestamp : $TIMESTAMP"
echo "  Operator  : $OPERATOR @ $HOSTNAME_STR"
echo "  Redis     : $REDIS_HOST:$REDIS_PORT"
echo "  Key       : $KILL_SWITCH_KEY"
echo ""

# ---------------------------------------------------------------------------
# Write kill switch to Redis (must complete << 100 ms)
# ---------------------------------------------------------------------------
START_MS=$(($(date +%s%N) / 1000000))

if ! redis-cli "${REDIS_ARGS[@]}" SET "$KILL_SWITCH_KEY" 1 > /dev/null; then
    echo "  ✗  FAILED: Could not write to Redis at $REDIS_HOST:$REDIS_PORT" >&2
    echo "  ✗  All running C++ kernels continue to poll Redis every 1ms." >&2
    echo "  ✗  Verify Redis connectivity and retry immediately." >&2
    exit 1
fi

# Write alert entry to Redis list for monitoring pickup.
ALERT_PAYLOAD="{\"event\":\"KILL_SWITCH_ACTIVATED\",\"ts\":\"$TIMESTAMP\",\"operator\":\"$OPERATOR\",\"host\":\"$HOSTNAME_STR\"}"
redis-cli "${REDIS_ARGS[@]}" LPUSH "$ALERT_KEY" "$ALERT_PAYLOAD" > /dev/null || true
redis-cli "${REDIS_ARGS[@]}" LTRIM  "$ALERT_KEY" 0 99             > /dev/null || true

END_MS=$(($(date +%s%N) / 1000000))
ELAPSED_MS=$(( END_MS - START_MS ))

# ---------------------------------------------------------------------------
# Verify the write
# ---------------------------------------------------------------------------
VERIFY=$(redis-cli "${REDIS_ARGS[@]}" GET "$KILL_SWITCH_KEY" 2>/dev/null || echo "")
if [[ "$VERIFY" != "1" ]]; then
    echo "  ✗  VERIFICATION FAILED: Key value is '$VERIFY' (expected '1')" >&2
    exit 1
fi

echo "  ✓  Kill switch SET in Redis (verified)."
echo "  ✓  Elapsed: ${ELAPSED_MS} ms"
echo "  ✓  All Kronos kernels will block new orders within 1–2 ms."
echo ""
echo "  ▶  To CLEAR the kill switch (resume trading):"
echo "     ./scripts/clear_kill_switch.sh"
echo ""
echo "  ▶  See runbook: infra/alerts/runbooks/RB-001-kill-switch.md"
echo ""

# Enforce < 100 ms constraint.
if [[ $ELAPSED_MS -ge 100 ]]; then
    echo "  ⚠  WARNING: Elapsed ${ELAPSED_MS}ms ≥ 100ms SLA. Check Redis latency." >&2
fi

exit 0
