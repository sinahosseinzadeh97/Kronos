// pre_trade_risk.hpp — Pre-trade risk checker for Project Kronos.
//
// Six checks, all completing in < 200 ns total on the hot path.
//
// CRITICAL: kill_switch_check() MUST NEVER BLOCK.
// Redis is read by a background side-thread into an atomic<bool>.
// The hot-path reads only the atomic — zero network I/O.
//
// All checks return RiskCheckResult{passed, reason_code}.
// On any failure: order is dropped, reason logged, alert fired.
//
// No dynamic allocation. No mutex on the hot path.
// All shared state accessed via atomics or read-only shared memory.

#pragma once

#include <atomic>
#include <cstdint>
#include <string_view>
#include <thread>
#include <type_traits>

namespace kronos::risk {

// ---------------------------------------------------------------------------
// Reason codes — packed into uint8_t for minimal log overhead.
// Mirrors kronos_risk_check_failures_total labels in Prometheus.
// ---------------------------------------------------------------------------

enum class RiskReasonCode : uint8_t {
    OK                   = 0,
    POSITION_LIMIT       = 1,  // Exceeds per-instrument position limit
    NOTIONAL_LIMIT       = 2,  // price × qty exceeds notional limit
    PRICE_SANITY         = 3,  // Price outside 5% band around best bid/ask
    KILL_SWITCH          = 4,  // Kill switch is active
    DRAWDOWN_BREACH      = 5,  // Intraday drawdown exceeded circuit breaker
    SELF_TRADE           = 6,  // Order would self-trade
};

[[nodiscard]] const char* risk_reason_name(RiskReasonCode code) noexcept;

// ---------------------------------------------------------------------------
// Result type — 2 bytes. Trivially copyable. Standard-layout.
// ---------------------------------------------------------------------------

struct RiskCheckResult {
    bool           passed;       // true = all checks passed
    RiskReasonCode reason_code;  // OK when passed, specific code on failure
};

static_assert(sizeof(RiskCheckResult) == 2);
static_assert(std::is_trivially_copyable_v<RiskCheckResult>);

// ---------------------------------------------------------------------------
// Position data — read from shared memory region (mapped by kernel).
// Must match the layout written by core/src/orderbook/... position tracker.
// ---------------------------------------------------------------------------

struct PositionEntry {
    int64_t instrument_id;
    int64_t net_position;   // Signed net qty × 10^8
    int64_t avg_price;      // × 10^8
    int64_t realized_pnl;   // × 10^8
    int64_t unrealized_pnl; // × 10^8
    uint8_t _pad[24];       // Pad to 64 bytes
};

static_assert(sizeof(PositionEntry) == 64);
static_assert(std::is_standard_layout_v<PositionEntry>);
static_assert(std::is_trivially_copyable_v<PositionEntry>);

// ---------------------------------------------------------------------------
// Shared-memory position table header (first bytes of shm region data).
// ---------------------------------------------------------------------------

inline constexpr std::size_t kMaxPositions = 1024;

struct PositionTableHeader {
    uint32_t count;       // Number of active position entries
    uint8_t  _pad[60];    // Pad to 64 bytes
};

// ---------------------------------------------------------------------------
// Risk limits configuration — set at startup, never mutated on hot path.
// ---------------------------------------------------------------------------

struct RiskLimits {
    int64_t max_position_qty;      // Max absolute net position × 10^8
    int64_t max_notional;          // Max order notional × 10^8
    int64_t price_band_bps;        // Allowed deviation from mid (default 500 = 5%)
    int64_t max_drawdown;          // Max intraday drawdown × 10^8 (positive value)
    int64_t drawdown_check_bps;    // Drawdown as bps of starting capital
};

// ---------------------------------------------------------------------------
// Open order map entry — for self-trade prevention.
// ---------------------------------------------------------------------------

struct OpenOrderEntry {
    uint64_t order_id;
    int64_t  instrument_id;
    int64_t  price;         // × 10^8
    int64_t  qty;           // × 10^8
    uint8_t  side;          // 0=Buy, 1=Sell
    uint8_t  _pad[7];
};

static_assert(std::is_trivially_copyable_v<OpenOrderEntry>);

inline constexpr std::size_t kMaxOpenOrdersForSTP = 4096;

// ---------------------------------------------------------------------------
// PreTradeRiskChecker
// ---------------------------------------------------------------------------

class PreTradeRiskChecker {
 public:
    /// positions_base: pointer to start of PositionTableHeader in shm region.
    /// limits: risk limits (copied at construction — immutable thereafter).
    /// redis_host / redis_port: for the kill-switch background thread.
    /// drawdown_key / kill_switch_key: Redis keys to poll.
    explicit PreTradeRiskChecker(
        const void*       positions_base,
        const RiskLimits& limits,
        const char*       redis_host,
        int               redis_port,
        const char*       kill_switch_key  = "kronos:kill_switch",
        const char*       drawdown_key     = "kronos:drawdown:intraday") noexcept;

    ~PreTradeRiskChecker() noexcept;

    // Non-copyable, non-movable.
    PreTradeRiskChecker(const PreTradeRiskChecker&) = delete;
    PreTradeRiskChecker& operator=(const PreTradeRiskChecker&) = delete;

    // -----------------------------------------------------------------------
    // Six individual checks (each < 40 ns on hot path).
    // -----------------------------------------------------------------------

    /// Check 1: Position limit — reads position from shared memory.
    /// Never touches Redis or any network resource.
    [[nodiscard]] RiskCheckResult position_limit_check(
        int64_t instrument_id,
        int64_t order_qty,
        uint8_t side) const noexcept;

    /// Check 2: Notional limit — price × qty < limit.
    [[nodiscard]] RiskCheckResult notional_limit_check(
        int64_t price,
        int64_t qty) const noexcept;

    /// Check 3: Price sanity — within price_band_bps of best bid/ask.
    /// best_bid and best_ask are provided by caller (from order book).
    [[nodiscard]] RiskCheckResult price_sanity_check(
        int64_t order_price,
        int64_t best_bid,
        int64_t best_ask) const noexcept;

    /// Check 4: Kill switch — reads atomic<bool>. ZERO network I/O.
    /// The atomic is refreshed every 1 ms by kill_switch_refresh_thread_.
    [[nodiscard]] RiskCheckResult kill_switch_check() const noexcept;

    /// Check 5: Drawdown circuit breaker — reads atomic<int64_t> P&L.
    /// The atomic is refreshed every 1 ms by drawdown_refresh_thread_.
    [[nodiscard]] RiskCheckResult drawdown_circuit_breaker() const noexcept;

    /// Check 6: Self-trade prevention — checks open orders map.
    [[nodiscard]] RiskCheckResult self_trade_prevention(
        int64_t instrument_id,
        uint8_t side,
        int64_t price) const noexcept;

    // -----------------------------------------------------------------------
    // Composite: run all 6 checks in sequence. First failure short-circuits.
    // Total budget: < 200 ns.
    // -----------------------------------------------------------------------
    [[nodiscard]] RiskCheckResult check_all(
        int64_t instrument_id,
        int64_t order_price,
        int64_t order_qty,
        uint8_t side,
        int64_t best_bid,
        int64_t best_ask) const noexcept;

    // -----------------------------------------------------------------------
    // Open order management (for self-trade prevention state).
    // Called by OrderManager on order create / terminal state transitions.
    // -----------------------------------------------------------------------

    bool register_open_order(const OpenOrderEntry& entry) noexcept;
    void remove_open_order(uint64_t order_id) noexcept;

    // -----------------------------------------------------------------------
    // Diagnostics — not on hot path.
    // -----------------------------------------------------------------------

    [[nodiscard]] bool is_kill_switch_active() const noexcept {
        return kill_switch_active_.load(std::memory_order_relaxed);
    }

    [[nodiscard]] int64_t current_drawdown() const noexcept {
        return intraday_pnl_.load(std::memory_order_relaxed);
    }

 private:
    /// Background thread: polls Redis kill-switch key every 1 ms.
    void kill_switch_refresh_loop() noexcept;

    /// Background thread: polls Redis drawdown P&L key every 1 ms.
    void drawdown_refresh_loop() noexcept;

    /// Find position for instrument_id in shared memory table.
    [[nodiscard]] const PositionEntry* find_position(
        int64_t instrument_id) const noexcept;

    // Shared memory layout (not owned — caller ensures lifetime).
    const PositionTableHeader* position_table_;

    // Risk limits (immutable after construction).
    RiskLimits limits_;

    // Redis connection config (for background threads only).
    char redis_host_[64];
    int  redis_port_;
    char kill_switch_key_[64];
    char drawdown_key_[64];

    // --- Atomics read on hot path (cache-line isolated) ---

    alignas(64) std::atomic<bool>    kill_switch_active_{false};
    alignas(64) std::atomic<int64_t> intraday_pnl_{0};

    // Open orders for self-trade prevention (flat array, lock-free linear scan).
    alignas(64) OpenOrderEntry open_orders_[kMaxOpenOrdersForSTP];
    std::atomic<uint32_t>      open_order_count_{0};

    // Background threads.
    std::thread        kill_switch_thread_;
    std::thread        drawdown_thread_;
    std::atomic<bool>  stop_threads_{false};
};

}  // namespace kronos::risk
