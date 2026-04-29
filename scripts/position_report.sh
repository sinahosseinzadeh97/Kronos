#!/usr/bin/env bash
# position_report.sh — Kronos live position report.
#
# Reads all positions from Redis, formats as a human-readable table.
# Columns: instrument, position_qty, avg_price, unrealized_pnl, realized_pnl.
#
# All monetary values are stored × 10^8 in Redis. This script converts
# them to human-readable decimals for display only (no trading logic).
#
# Redis key structure:
#   kronos:position:<instrument_id>
#     HSET fields: net_position, avg_price, unrealized_pnl, realized_pnl,
#                  instrument_name, last_updated_ns
#
# USAGE:
#   ./scripts/position_report.sh [--redis-host HOST] [--redis-port PORT]

set -euo pipefail

REDIS_HOST="${KRONOS_REDIS_HOST:-127.0.0.1}"
REDIS_PORT="${KRONOS_REDIS_PORT:-6379}"
REDIS_PASSWORD="${KRONOS_REDIS_PASSWORD:-}"

while [[ $# -gt 0 ]]; do
    case "$1" in
        --redis-host) REDIS_HOST="$2"; shift 2 ;;
        --redis-port) REDIS_PORT="$2"; shift 2 ;;
        --password)   REDIS_PASSWORD="$2"; shift 2 ;;
        *) echo "Unknown flag: $1" >&2; exit 1 ;;
    esac
done

REDIS_ARGS=(-h "$REDIS_HOST" -p "$REDIS_PORT")
if [[ -n "$REDIS_PASSWORD" ]]; then
    REDIS_ARGS+=(-a "$REDIS_PASSWORD")
fi

TIMESTAMP=$(date -u +"%Y-%m-%dT%H:%M:%S.%3NZ")

# ---------------------------------------------------------------------------
# Helper: convert int64 × 10^8 to decimal string with 8 decimal places.
# Pure bash arithmetic — no bc, no awk floats.
# ---------------------------------------------------------------------------
format_price() {
    local raw="$1"
    local sign=""
    if [[ "$raw" == -* ]]; then
        sign="-"
        raw="${raw#-}"
    fi
    local int_part=$(( raw / 100000000 ))
    local frac_part=$(( raw % 100000000 ))
    # Zero-pad fraction to 8 digits.
    printf "%s%d.%08d" "$sign" "$int_part" "$frac_part"
}

# ---------------------------------------------------------------------------
# Fetch all position keys from Redis.
# ---------------------------------------------------------------------------
mapfile -t POSITION_KEYS < <(
    redis-cli "${REDIS_ARGS[@]}" KEYS "kronos:position:*" 2>/dev/null | sort
)

echo ""
echo "╔══════════════════════════════════════════════════════════════════════════════════════════╗"
echo "║                         KRONOS — LIVE POSITION REPORT                                  ║"
echo "╚══════════════════════════════════════════════════════════════════════════════════════════╝"
echo ""
printf "  Report Time : %s\n" "$TIMESTAMP"
printf "  Redis       : %s:%s\n" "$REDIS_HOST" "$REDIS_PORT"
printf "  Positions   : %d\n" "${#POSITION_KEYS[@]}"
echo ""

if [[ "${#POSITION_KEYS[@]}" -eq 0 ]]; then
    echo "  No positions found in Redis."
    echo ""
    exit 0
fi

# ---------------------------------------------------------------------------
# Table header
# ---------------------------------------------------------------------------
DIVIDER="  +----------------------+------------------+------------------+--------------------+--------------------+"
echo "$DIVIDER"
printf "  | %-20s | %-16s | %-16s | %-18s | %-18s |\n" \
    "INSTRUMENT" "POSITION QTY" "AVG PRICE" "UNREALIZED P&L" "REALIZED P&L"
echo "$DIVIDER"

# ---------------------------------------------------------------------------
# Total P&L accumulators (in int64 × 10^8 units).
# ---------------------------------------------------------------------------
TOTAL_UNREALIZED=0
TOTAL_REALIZED=0

# ---------------------------------------------------------------------------
# Iterate positions
# ---------------------------------------------------------------------------
for key in "${POSITION_KEYS[@]}"; do
    # Extract instrument id from key suffix.
    INSTRUMENT_ID="${key#kronos:position:}"

    # Fetch all hash fields.
    declare -A fields=()
    while IFS= read -r field && IFS= read -r value; do
        fields["$field"]="$value"
    done < <(redis-cli "${REDIS_ARGS[@]}" HGETALL "$key" 2>/dev/null)

    NET_POS="${fields[net_position]:-0}"
    AVG_PRICE="${fields[avg_price]:-0}"
    UNREALIZED="${fields[unrealized_pnl]:-0}"
    REALIZED="${fields[realized_pnl]:-0}"
    INSTR_NAME="${fields[instrument_name]:-$INSTRUMENT_ID}"

    # Accumulate totals.
    TOTAL_UNREALIZED=$(( TOTAL_UNREALIZED + UNREALIZED ))
    TOTAL_REALIZED=$(( TOTAL_REALIZED + REALIZED ))

    # Format display values.
    NET_POS_FMT=$(format_price "$NET_POS")
    AVG_FMT=$(format_price "$AVG_PRICE")
    UNREAL_FMT=$(format_price "$UNREALIZED")
    REAL_FMT=$(format_price "$REALIZED")

    printf "  | %-20s | %16s | %16s | %18s | %18s |\n" \
        "$INSTR_NAME" "$NET_POS_FMT" "$AVG_FMT" "$UNREAL_FMT" "$REAL_FMT"

    unset fields
    declare -A fields=()
done

echo "$DIVIDER"

# Total row.
printf "  | %-20s | %-16s | %-16s | %18s | %18s |\n" \
    "TOTAL" "" "" \
    "$(format_price "$TOTAL_UNREALIZED")" \
    "$(format_price "$TOTAL_REALIZED")"
echo "$DIVIDER"
echo ""

# ---------------------------------------------------------------------------
# Kill switch status
# ---------------------------------------------------------------------------
KS_STATUS=$(redis-cli "${REDIS_ARGS[@]}" GET "kronos:kill_switch" 2>/dev/null || echo "?")
if [[ "$KS_STATUS" == "1" ]]; then
    echo "  ⚠  KILL SWITCH: ACTIVE — new orders are BLOCKED"
elif [[ "$KS_STATUS" == "0" || -z "$KS_STATUS" ]]; then
    echo "  ✓  Kill switch: CLEAR (trading enabled)"
else
    echo "  ?  Kill switch status: UNKNOWN ($KS_STATUS)"
fi

# Regime state.
REGIME=$(redis-cli "${REDIS_ARGS[@]}" GET "kronos:regime:current" 2>/dev/null || echo "unknown")
echo "  ✓  Current regime: $REGIME"
echo ""

exit 0
