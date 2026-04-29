#!/usr/bin/env bash
# clear_kill_switch.sh — Kronos kill switch CLEAR (resume trading).
#
# Requires the operator to type CONFIRM before clearing the Redis key.
# Logs operator identity and timestamp for audit trail.
#
# USAGE:
#   ./scripts/clear_kill_switch.sh [--redis-host HOST] [--redis-port PORT]
#
# EXIT CODES:
#   0 = Kill switch cleared successfully
#   1 = Redis unavailable or operator did not confirm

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
# Operator confirmation
# ---------------------------------------------------------------------------
TIMESTAMP=$(date -u +"%Y-%m-%dT%H:%M:%S.%3NZ")
OPERATOR="${USER:-unknown}"
HOSTNAME_STR=$(hostname -s 2>/dev/null || echo "unknown")

echo ""
echo "╔══════════════════════════════════════════════════════════════╗"
echo "║            KRONOS KILL SWITCH — CLEAR REQUEST               ║"
echo "╚══════════════════════════════════════════════════════════════╝"
echo ""
echo "  Timestamp : $TIMESTAMP"
echo "  Operator  : $OPERATOR @ $HOSTNAME_STR"
echo "  Redis     : $REDIS_HOST:$REDIS_PORT"
echo "  Key       : $KILL_SWITCH_KEY"
echo ""

# Check current state
CURRENT=$(redis-cli "${REDIS_ARGS[@]}" GET "$KILL_SWITCH_KEY" 2>/dev/null || echo "")
if [[ "$CURRENT" != "1" ]]; then
    echo "  ℹ  Kill switch is NOT currently set (value='$CURRENT')."
    echo "  ℹ  Nothing to clear."
    exit 0
fi

echo "  ⚠  Kill switch is ACTIVE. Clearing will re-enable live trading."
echo ""
read -r -p "WARNING: This will re-enable live trading. Type CONFIRM to proceed: " RESPONSE

if [[ "$RESPONSE" != "CONFIRM" ]]; then
    echo ""
    echo "  ✗  Aborted. Operator did not type CONFIRM (got: '$RESPONSE')."
    echo "  ✗  Kill switch remains ACTIVE. No orders will be sent."
    exit 1
fi

# ---------------------------------------------------------------------------
# Clear the kill switch
# ---------------------------------------------------------------------------
if ! redis-cli "${REDIS_ARGS[@]}" DEL "$KILL_SWITCH_KEY" > /dev/null; then
    echo "  ✗  FAILED: Could not clear key in Redis at $REDIS_HOST:$REDIS_PORT" >&2
    exit 1
fi

# ---------------------------------------------------------------------------
# Log the clear event
# ---------------------------------------------------------------------------
CLEAR_TIMESTAMP=$(date -u +"%Y-%m-%dT%H:%M:%S.%3NZ")
ALERT_PAYLOAD="{\"event\":\"KILL_SWITCH_CLEARED\",\"ts\":\"$CLEAR_TIMESTAMP\",\"operator\":\"$OPERATOR\",\"host\":\"$HOSTNAME_STR\"}"
redis-cli "${REDIS_ARGS[@]}" LPUSH "$ALERT_KEY" "$ALERT_PAYLOAD" > /dev/null || true
redis-cli "${REDIS_ARGS[@]}" LTRIM  "$ALERT_KEY" 0 99             > /dev/null || true

# ---------------------------------------------------------------------------
# Verify
# ---------------------------------------------------------------------------
VERIFY=$(redis-cli "${REDIS_ARGS[@]}" GET "$KILL_SWITCH_KEY" 2>/dev/null || echo "")
if [[ -n "$VERIFY" ]]; then
    echo "  ✗  VERIFICATION FAILED: Key still exists with value '$VERIFY'" >&2
    exit 1
fi

echo ""
echo "  ✓  Kill switch CLEARED at $CLEAR_TIMESTAMP"
echo "  ✓  Operator: $OPERATOR @ $HOSTNAME_STR"
echo "  ✓  Live trading is now RE-ENABLED."
echo ""
echo "  ⚠  Remember: this does NOT cancel open orders already sent to the exchange."
echo "  ⚠  Verify open order state before resuming trading."
echo ""

exit 0
