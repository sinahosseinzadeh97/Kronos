// order_manager.hpp — Order lifecycle manager for Project Kronos.
//
// Tracks orders from PENDING → SENT → ACKED → PARTIALLY_FILLED
//          → FILLED | CANCELLED | REJECTED.
//
// CONSTRAINT: No strategy reaches live trading without passing
// walk_forward_runner.py DeploymentGateError gate (Phase 4).
// See research/backtest/walk_forward_runner.py for the gate logic.
//
// State transitions are logged to TimescaleDB asynchronously via a
// dedicated logging thread — the hot-path (state machine) never blocks
// on I/O. Order IDs are generated via rdtsc() XOR strategy_id for
// uniqueness and approximate time-sortability.
//
// No dynamic allocation on the hot path. Open orders are tracked in a
// fixed-capacity flat array. The async logger drains an SPSC ring.

#pragma once

#include <array>
#include <atomic>
#include <cstdint>
#include <cstring>
#include <string_view>
#include <thread>
#include <type_traits>

#include "ipc/spsc_ring.hpp"

namespace kronos::oms {

// ---------------------------------------------------------------------------
// Order lifecycle states
// ---------------------------------------------------------------------------

enum class OrderState : uint8_t {
    PENDING          = 0,  // Created, pre-trade risk checks in progress
    SENT             = 1,  // Submitted to venue gateway
    ACKED            = 2,  // Venue acknowledged (exchange order ID received)
    PARTIALLY_FILLED = 3,  // One or more partial fills received
    FILLED           = 4,  // Fully filled
    CANCELLED        = 5,  // Cancelled by us or venue
    REJECTED         = 6,  // Rejected by pre-trade risk or venue
};

// Human-readable state name (for logging only — not on hot path).
[[nodiscard]] const char* order_state_name(OrderState s) noexcept;

// ---------------------------------------------------------------------------
// Side
// ---------------------------------------------------------------------------

enum class Side : uint8_t {
    Buy  = 0,
    Sell = 1,
};

// ---------------------------------------------------------------------------
// Order record — 128 bytes, cache-line aligned.
// No pointers. Standard-layout. Trivially copyable for IPC/memcpy.
// ---------------------------------------------------------------------------

struct alignas(64) OrderRecord {
    uint64_t   order_id;           // rdtsc() XOR strategy_id
    uint64_t   strategy_id;        // Strategy that submitted this order
    uint64_t   venue_order_id;     // Exchange-assigned order ID (0 until ACKED)
    int64_t    instrument_id;      // Instrument identifier
    int64_t    price;              // Limit price × 10^8 (0 for market orders)
    int64_t    qty;                // Original quantity × 10^8
    int64_t    filled_qty;         // Cumulative filled quantity × 10^8
    int64_t    avg_fill_price;     // Volume-weighted avg fill price × 10^8
    uint64_t   created_ns;         // rdtsc-derived creation timestamp (ns)
    uint64_t   last_updated_ns;    // Last state transition timestamp (ns)
    OrderState state;              // Current lifecycle state
    Side       side;               // Buy or Sell
    uint8_t    venue_id;           // Routing venue (index)
    uint8_t    _pad[5];            // Alignment padding to 128 bytes
};

static_assert(sizeof(OrderRecord) == 128,
              "OrderRecord must be exactly 128 bytes");
static_assert(std::is_standard_layout_v<OrderRecord>,
              "OrderRecord must be standard-layout for IPC");
static_assert(std::is_trivially_copyable_v<OrderRecord>,
              "OrderRecord must be trivially copyable");

// ---------------------------------------------------------------------------
// Async log entry — written to SPSC ring, drained by logging thread.
// ---------------------------------------------------------------------------

struct OrderLogEntry {
    uint64_t   order_id;
    uint64_t   strategy_id;
    uint64_t   venue_order_id;
    int64_t    instrument_id;
    int64_t    price;
    int64_t    qty;
    int64_t    filled_qty;
    int64_t    avg_fill_price;
    uint64_t   event_ns;           // Timestamp of this transition
    OrderState from_state;
    OrderState to_state;
    uint8_t    venue_id;
    uint8_t    _pad[5];
};

static_assert(std::is_standard_layout_v<OrderLogEntry>);
static_assert(std::is_trivially_copyable_v<OrderLogEntry>);

// ---------------------------------------------------------------------------
// Fill notification — emitted when a fill is received from gateway.
// ---------------------------------------------------------------------------

struct FillNotification {
    uint64_t order_id;
    uint64_t venue_order_id;
    int64_t  fill_price;    // × 10^8
    int64_t  fill_qty;      // × 10^8
    uint64_t fill_ns;       // Fill timestamp from venue
    bool     is_last_fill;  // True if this fill completes the order
    uint8_t  _pad[7];
};

static_assert(std::is_standard_layout_v<FillNotification>);
static_assert(std::is_trivially_copyable_v<FillNotification>);

// ---------------------------------------------------------------------------
// OrderManager
// ---------------------------------------------------------------------------

/// Maximum number of open orders tracked simultaneously.
inline constexpr std::size_t kMaxOpenOrders = 4096;

/// Capacity of the async log SPSC ring.
inline constexpr std::size_t kLogRingCapacity = 8192;

/// TimescaleDB async logger callback type.
/// Implementations must be non-blocking (enqueue to outbound queue).
using LoggerFn = void (*)(const OrderLogEntry&, void* ctx) noexcept;

class OrderManager {
 public:
    /// Construct. logger_fn must remain valid for the lifetime of OrderManager.
    /// ctx is passed to every logger_fn call.
    explicit OrderManager(LoggerFn logger_fn, void* ctx) noexcept;

    ~OrderManager() noexcept;

    // Non-copyable, non-movable.
    OrderManager(const OrderManager&) = delete;
    OrderManager& operator=(const OrderManager&) = delete;

    /// Generate a unique order ID: rdtsc() XOR strategy_id.
    /// Monotonically increasing within a strategy for a given run.
    [[nodiscard]] static uint64_t generate_order_id(uint64_t strategy_id) noexcept;

    /// Create a new order in PENDING state.
    /// Returns nullptr if the open-order table is full.
    [[nodiscard]] OrderRecord* create_order(
        uint64_t strategy_id,
        int64_t  instrument_id,
        int64_t  price,
        int64_t  qty,
        Side     side,
        uint8_t  venue_id) noexcept;

    /// Transition PENDING → SENT after gateway submission.
    /// Returns false if order_id not found or transition is invalid.
    bool mark_sent(uint64_t order_id) noexcept;

    /// Transition SENT → ACKED after exchange acknowledgement.
    bool mark_acked(uint64_t order_id, uint64_t venue_order_id) noexcept;

    /// Apply a fill notification. Transitions to PARTIALLY_FILLED or FILLED.
    bool apply_fill(const FillNotification& fill) noexcept;

    /// Transition any live state → CANCELLED.
    bool mark_cancelled(uint64_t order_id) noexcept;

    /// Transition PENDING/SENT → REJECTED.
    bool mark_rejected(uint64_t order_id) noexcept;

    /// Look up an order record by order_id. Returns nullptr if not found.
    [[nodiscard]] const OrderRecord* find(uint64_t order_id) const noexcept;

    /// Number of open (non-terminal) orders.
    [[nodiscard]] std::size_t open_order_count() const noexcept;

    /// Iterate open orders. Calls fn(record) for each non-terminal order.
    template <typename Fn>
    void for_each_open_order(Fn&& fn) const noexcept {
        for (std::size_t i = 0; i < kMaxOpenOrders; ++i) {
            const auto& rec = orders_[i];
            if (rec.order_id == 0) continue;
            const auto s = rec.state;
            if (s == OrderState::FILLED ||
                s == OrderState::CANCELLED ||
                s == OrderState::REJECTED) {
                continue;
            }
            fn(rec);
        }
    }

 private:
    /// Find a slot for order_id. Returns index or kMaxOpenOrders on miss.
    [[nodiscard]] std::size_t find_slot(uint64_t order_id) const noexcept;

    /// Find an empty slot. Returns index or kMaxOpenOrders on full.
    [[nodiscard]] std::size_t find_empty_slot() const noexcept;

    /// Log a state transition asynchronously (never blocks).
    void log_transition(const OrderRecord& rec,
                        OrderState from,
                        OrderState to) noexcept;

    /// Background thread: drains log_ring_ and calls logger_fn_.
    void log_drain_loop() noexcept;

    // Fixed-capacity order table. Index by (order_id % kMaxOpenOrders).
    // Linear probe on collision (rare — table is sparse in practice).
    alignas(64) OrderRecord orders_[kMaxOpenOrders];

    // SPSC ring for async logging: hot path pushes, drain thread pops.
    ipc::SpscRing<OrderLogEntry, kLogRingCapacity> log_ring_;

    LoggerFn        logger_fn_;
    void*           logger_ctx_;
    std::thread     log_thread_;
    std::atomic<bool> stop_log_thread_{false};
};

}  // namespace kronos::oms
