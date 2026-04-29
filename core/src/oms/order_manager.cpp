// order_manager.cpp — Implementation of OrderManager for Project Kronos.
//
// CONSTRAINT: No strategy reaches this code without passing the
// walk_forward_runner.py DeploymentGateError gate (Phase 4).
// See: research/backtest/walk_forward_runner.py — check for DeploymentGateError.
// Any strategy that raises DeploymentGateError is BLOCKED from live deployment.
//
// Hot path: create_order → mark_sent → mark_acked → apply_fill
// All state transitions are O(1) (hash-like index + linear probe).
// TimescaleDB logging is fire-and-forget via SPSC ring to drain thread.
//
// order_id = rdtsc() XOR strategy_id
//   - rdtsc provides ~ns-resolution monotonic source (sortable)
//   - XOR strategy_id ensures cross-strategy uniqueness
//   - No locks, no system calls on hot path

#include "oms/order_manager.hpp"

#include <cstring>
#include <stdexcept>

// rdtsc() intrinsic
#if defined(__x86_64__) || defined(_M_X64)
    #include <x86intrin.h>
    static inline uint64_t rdtsc_now() noexcept { return __rdtsc(); }
#elif defined(__aarch64__)
    // ARM64: use virtual counter
    static inline uint64_t rdtsc_now() noexcept {
        uint64_t val;
        __asm__ volatile("mrs %0, cntvct_el0" : "=r"(val));
        return val;
    }
#else
    #include <ctime>
    static inline uint64_t rdtsc_now() noexcept {
        struct timespec ts;
        clock_gettime(CLOCK_MONOTONIC_RAW, &ts);
        return static_cast<uint64_t>(ts.tv_sec) * 1'000'000'000ULL +
               static_cast<uint64_t>(ts.tv_nsec);
    }
#endif

namespace kronos::oms {

// ---------------------------------------------------------------------------
// Helper: state name
// ---------------------------------------------------------------------------

const char* order_state_name(OrderState s) noexcept {
    switch (s) {
        case OrderState::PENDING:          return "PENDING";
        case OrderState::SENT:             return "SENT";
        case OrderState::ACKED:            return "ACKED";
        case OrderState::PARTIALLY_FILLED: return "PARTIALLY_FILLED";
        case OrderState::FILLED:           return "FILLED";
        case OrderState::CANCELLED:        return "CANCELLED";
        case OrderState::REJECTED:         return "REJECTED";
        default:                           return "UNKNOWN";
    }
}

// ---------------------------------------------------------------------------
// Construction / destruction
// ---------------------------------------------------------------------------

OrderManager::OrderManager(LoggerFn logger_fn, void* ctx) noexcept
    : logger_fn_{logger_fn}, logger_ctx_{ctx} {
    // Zero entire order table — all order_id == 0 means "empty slot".
    std::memset(orders_, 0, sizeof(orders_));

    // Start background drain thread.
    log_thread_ = std::thread([this] { log_drain_loop(); });
}

OrderManager::~OrderManager() noexcept {
    stop_log_thread_.store(true, std::memory_order_release);
    if (log_thread_.joinable()) {
        log_thread_.join();
    }
}

// ---------------------------------------------------------------------------
// order_id generation: rdtsc() XOR strategy_id
// ---------------------------------------------------------------------------

/*static*/ uint64_t OrderManager::generate_order_id(uint64_t strategy_id) noexcept {
    return rdtsc_now() ^ strategy_id;
}

// ---------------------------------------------------------------------------
// Slot management
// ---------------------------------------------------------------------------

std::size_t OrderManager::find_slot(uint64_t order_id) const noexcept {
    if (order_id == 0) return kMaxOpenOrders;  // 0 == empty sentinel

    // Primary hash index.
    std::size_t idx = static_cast<std::size_t>(order_id % kMaxOpenOrders);

    for (std::size_t i = 0; i < kMaxOpenOrders; ++i) {
        const std::size_t probe = (idx + i) % kMaxOpenOrders;
        if (orders_[probe].order_id == order_id) {
            return probe;
        }
        if (orders_[probe].order_id == 0) {
            // Hit an empty slot — order not present.
            return kMaxOpenOrders;
        }
    }
    return kMaxOpenOrders;
}

std::size_t OrderManager::find_empty_slot() const noexcept {
    // This fallback should not be called — use find_empty_slot_for() instead.
    // Kept for ABI compatibility with the header declaration.
    for (std::size_t i = 0; i < kMaxOpenOrders; ++i) {
        if (orders_[i].order_id == 0) {
            return i;
        }
    }
    return kMaxOpenOrders;
}

// Find an empty slot using open-addressing from the hash of order_id.
// This ensures find_slot() (which probes from the same hash) will find it.
static std::size_t find_empty_slot_for(
    const OrderRecord* orders, uint64_t order_id) noexcept {
    const std::size_t start = static_cast<std::size_t>(order_id % kMaxOpenOrders);
    for (std::size_t i = 0; i < kMaxOpenOrders; ++i) {
        const std::size_t probe = (start + i) % kMaxOpenOrders;
        if (orders[probe].order_id == 0) {
            return probe;
        }
    }
    return kMaxOpenOrders;
}

// ---------------------------------------------------------------------------
// Create order
// ---------------------------------------------------------------------------

OrderRecord* OrderManager::create_order(
    uint64_t strategy_id,
    int64_t  instrument_id,
    int64_t  price,
    int64_t  qty,
    Side     side,
    uint8_t  venue_id) noexcept {

    const uint64_t oid = generate_order_id(strategy_id);

    const std::size_t slot = find_empty_slot_for(orders_, oid);
    if (slot == kMaxOpenOrders) [[unlikely]] {
        // Order table full — should never happen with kMaxOpenOrders = 4096.
        return nullptr;
    }
    const uint64_t now = rdtsc_now();

    OrderRecord& rec = orders_[slot];
    std::memset(&rec, 0, sizeof(OrderRecord));
    rec.order_id       = oid;
    rec.strategy_id    = strategy_id;
    rec.instrument_id  = instrument_id;
    rec.price          = price;
    rec.qty            = qty;
    rec.side           = side;
    rec.venue_id       = venue_id;
    rec.state          = OrderState::PENDING;
    rec.created_ns     = now;
    rec.last_updated_ns = now;

    log_transition(rec, OrderState::PENDING, OrderState::PENDING);
    return &rec;
}

// ---------------------------------------------------------------------------
// State transitions
// ---------------------------------------------------------------------------

bool OrderManager::mark_sent(uint64_t order_id) noexcept {
    const std::size_t slot = find_slot(order_id);
    if (slot == kMaxOpenOrders) [[unlikely]] return false;

    OrderRecord& rec = orders_[slot];
    if (rec.state != OrderState::PENDING) [[unlikely]] return false;

    const OrderState from = rec.state;
    rec.state            = OrderState::SENT;
    rec.last_updated_ns  = rdtsc_now();
    log_transition(rec, from, rec.state);
    return true;
}

bool OrderManager::mark_acked(uint64_t order_id, uint64_t venue_order_id) noexcept {
    const std::size_t slot = find_slot(order_id);
    if (slot == kMaxOpenOrders) [[unlikely]] return false;

    OrderRecord& rec = orders_[slot];
    if (rec.state != OrderState::SENT) [[unlikely]] return false;

    const OrderState from = rec.state;
    rec.state            = OrderState::ACKED;
    rec.venue_order_id   = venue_order_id;
    rec.last_updated_ns  = rdtsc_now();
    log_transition(rec, from, rec.state);
    return true;
}

bool OrderManager::apply_fill(const FillNotification& fill) noexcept {
    const std::size_t slot = find_slot(fill.order_id);
    if (slot == kMaxOpenOrders) [[unlikely]] return false;

    OrderRecord& rec = orders_[slot];
    const OrderState from = rec.state;

    // Acceptable states for a fill.
    if (from != OrderState::ACKED &&
        from != OrderState::PARTIALLY_FILLED) [[unlikely]] {
        return false;
    }

    // Update fill tracking — keep VWAP in integer arithmetic.
    // avg_price = (existing_avg × existing_qty + fill_price × fill_qty)
    //             / (existing_qty + fill_qty)
    // Use __int128 for intermediates: prices (×10^8) × quantities (×10^8) overflow int64.
    const int64_t new_filled = rec.filled_qty + fill.fill_qty;
    if (new_filled > 0) {
#if defined(__GNUC__) || defined(__clang__)
        __extension__ typedef __int128 int128_t;
        const int128_t weighted_sum =
            (int128_t)rec.avg_fill_price * rec.filled_qty +
            (int128_t)fill.fill_price    * fill.fill_qty;
        rec.avg_fill_price = static_cast<int64_t>(weighted_sum / new_filled);
#else
        // Fallback: divide first to avoid overflow (loses some precision).
        rec.avg_fill_price = (rec.avg_fill_price / new_filled) * rec.filled_qty +
                             (fill.fill_price    / new_filled) * fill.fill_qty;
#endif
    }
    rec.filled_qty      = new_filled;
    rec.last_updated_ns = fill.fill_ns;

    if (fill.is_last_fill || rec.filled_qty >= rec.qty) {
        rec.state = OrderState::FILLED;
    } else {
        rec.state = OrderState::PARTIALLY_FILLED;
    }

    log_transition(rec, from, rec.state);

    // Free the slot if terminal.
    if (rec.state == OrderState::FILLED) {
        // Keep record for a short drain window; actual eviction handled
        // by the drain thread after logging. For now we leave the slot
        // populated (logged). The caller is responsible for STP cleanup.
    }

    return true;
}

bool OrderManager::mark_cancelled(uint64_t order_id) noexcept {
    const std::size_t slot = find_slot(order_id);
    if (slot == kMaxOpenOrders) [[unlikely]] return false;

    OrderRecord& rec = orders_[slot];
    const OrderState s = rec.state;

    // Cancellation valid from any non-terminal state.
    if (s == OrderState::FILLED ||
        s == OrderState::CANCELLED ||
        s == OrderState::REJECTED) [[unlikely]] {
        return false;
    }

    const OrderState from = rec.state;
    rec.state            = OrderState::CANCELLED;
    rec.last_updated_ns  = rdtsc_now();
    log_transition(rec, from, rec.state);
    return true;
}

bool OrderManager::mark_rejected(uint64_t order_id) noexcept {
    const std::size_t slot = find_slot(order_id);
    if (slot == kMaxOpenOrders) [[unlikely]] return false;

    OrderRecord& rec = orders_[slot];
    if (rec.state != OrderState::PENDING &&
        rec.state != OrderState::SENT) [[unlikely]] {
        return false;
    }

    const OrderState from = rec.state;
    rec.state            = OrderState::REJECTED;
    rec.last_updated_ns  = rdtsc_now();
    log_transition(rec, from, rec.state);
    return true;
}

// ---------------------------------------------------------------------------
// Lookup
// ---------------------------------------------------------------------------

const OrderRecord* OrderManager::find(uint64_t order_id) const noexcept {
    const std::size_t slot = find_slot(order_id);
    if (slot == kMaxOpenOrders) return nullptr;
    return &orders_[slot];
}

std::size_t OrderManager::open_order_count() const noexcept {
    std::size_t count = 0;
    for (std::size_t i = 0; i < kMaxOpenOrders; ++i) {
        if (orders_[i].order_id == 0) continue;
        const auto s = orders_[i].state;
        if (s != OrderState::FILLED &&
            s != OrderState::CANCELLED &&
            s != OrderState::REJECTED) {
            ++count;
        }
    }
    return count;
}

// ---------------------------------------------------------------------------
// Async logging
// ---------------------------------------------------------------------------

void OrderManager::log_transition(const OrderRecord& rec,
                                   OrderState from,
                                   OrderState to) noexcept {
    OrderLogEntry entry{};
    entry.order_id       = rec.order_id;
    entry.strategy_id    = rec.strategy_id;
    entry.venue_order_id = rec.venue_order_id;
    entry.instrument_id  = rec.instrument_id;
    entry.price          = rec.price;
    entry.qty            = rec.qty;
    entry.filled_qty     = rec.filled_qty;
    entry.avg_fill_price = rec.avg_fill_price;
    entry.event_ns       = rec.last_updated_ns;
    entry.from_state     = from;
    entry.to_state       = to;
    entry.venue_id       = rec.venue_id;

    // Non-blocking push. If ring is full, we drop the log entry rather than
    // stall the hot path. The drain thread should keep pace easily at 8192
    // ring capacity vs. typical order rates.
    log_ring_.push(entry);  // returns false on full — silently dropped
}

void OrderManager::log_drain_loop() noexcept {
    OrderLogEntry entry{};
    while (!stop_log_thread_.load(std::memory_order_acquire)) {
        while (log_ring_.pop(entry)) {
            if (logger_fn_ != nullptr) {
                logger_fn_(entry, logger_ctx_);
            }
        }
        // Tight-loop is intentional: drain latency target < 1 ms.
        // In production this thread is pinned to a dedicated core.
    }

    // Drain any remaining entries on shutdown.
    while (log_ring_.pop(entry)) {
        if (logger_fn_ != nullptr) {
            logger_fn_(entry, logger_ctx_);
        }
    }
}

}  // namespace kronos::oms
