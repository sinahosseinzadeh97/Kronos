// pre_trade_risk.cpp — Implementation of PreTradeRiskChecker for Project Kronos.
//
// CRITICAL DESIGN: kill_switch_check() and drawdown_circuit_breaker() are
// ZERO-LATENCY on the hot path. They read only std::atomic<bool> and
// std::atomic<int64_t> respectively. No system calls. No network I/O.
//
// Background threads poll Redis every 1 ms and update the atomics.
// If Redis is unavailable, the kill switch STAYS ACTIVE (fail-safe).
// The hot path can never be blocked by Redis connectivity.
//
// Redis client: minimal hiredis calls in background threads only.
// hiredis connects are NOT on the hot path.

// redis_port_, redis_host_, kill_switch_key_, drawdown_key_ are used only
// inside KRONOS_HAS_HIREDIS guards. Suppress the warning when hiredis is absent.
#if defined(__clang__)
    #pragma clang diagnostic push
    #pragma clang diagnostic ignored "-Wunused-private-field"
#endif

#include "oms/pre_trade_risk.hpp"

#if defined(__clang__)
    #pragma clang diagnostic pop
#endif

#include <cstring>
#include <cstdio>
#include <cstdlib>
#include <cerrno>

// hiredis — minimal Redis client for background threads only.
// If hiredis is not available, background polling is a no-op stub.
#if defined(KRONOS_HAS_HIREDIS)
    #include <hiredis/hiredis.h>
#endif

// POSIX sleep for background thread interval.
#include <unistd.h>  // usleep

namespace kronos::risk {

// ---------------------------------------------------------------------------
// Helper: reason name
// ---------------------------------------------------------------------------

const char* risk_reason_name(RiskReasonCode code) noexcept {
    switch (code) {
        case RiskReasonCode::OK:               return "OK";
        case RiskReasonCode::POSITION_LIMIT:   return "POSITION_LIMIT";
        case RiskReasonCode::NOTIONAL_LIMIT:   return "NOTIONAL_LIMIT";
        case RiskReasonCode::PRICE_SANITY:     return "PRICE_SANITY";
        case RiskReasonCode::KILL_SWITCH:      return "KILL_SWITCH";
        case RiskReasonCode::DRAWDOWN_BREACH:  return "DRAWDOWN_BREACH";
        case RiskReasonCode::SELF_TRADE:       return "SELF_TRADE";
        default:                               return "UNKNOWN";
    }
}

// ---------------------------------------------------------------------------
// Construction
// ---------------------------------------------------------------------------

PreTradeRiskChecker::PreTradeRiskChecker(
    const void*       positions_base,
    const RiskLimits& limits,
    const char*       redis_host,
    int               redis_port,
    const char*       kill_switch_key,
    const char*       drawdown_key) noexcept
    : position_table_{static_cast<const PositionTableHeader*>(positions_base)},
      limits_{limits},
      redis_port_{redis_port} {

    // Copy Redis config strings (bounded, no heap allocation).
    std::strncpy(redis_host_,       redis_host,       sizeof(redis_host_) - 1);
    std::strncpy(kill_switch_key_,  kill_switch_key,  sizeof(kill_switch_key_) - 1);
    std::strncpy(drawdown_key_,     drawdown_key,     sizeof(drawdown_key_) - 1);
    redis_host_[sizeof(redis_host_) - 1]           = '\0';
    kill_switch_key_[sizeof(kill_switch_key_) - 1] = '\0';
    drawdown_key_[sizeof(drawdown_key_) - 1]       = '\0';

    // Zero open orders table.
    std::memset(open_orders_, 0, sizeof(open_orders_));

    // IMPORTANT: Kill switch starts ACTIVE (fail-safe) until first Redis poll
    // confirms it is cleared. This prevents stale-state live trading.
    kill_switch_active_.store(true, std::memory_order_release);
    intraday_pnl_.store(0, std::memory_order_release);

    // Launch background polling threads.
    kill_switch_thread_ = std::thread([this] { kill_switch_refresh_loop(); });
    drawdown_thread_    = std::thread([this] { drawdown_refresh_loop(); });
}

PreTradeRiskChecker::~PreTradeRiskChecker() noexcept {
    stop_threads_.store(true, std::memory_order_release);
    if (kill_switch_thread_.joinable()) kill_switch_thread_.join();
    if (drawdown_thread_.joinable())    drawdown_thread_.join();
}

// ---------------------------------------------------------------------------
// Check 1: Position limit
// ---------------------------------------------------------------------------

RiskCheckResult PreTradeRiskChecker::position_limit_check(
    int64_t instrument_id,
    int64_t order_qty,
    uint8_t side) const noexcept {

    const PositionEntry* pos = find_position(instrument_id);
    int64_t net = (pos != nullptr) ? pos->net_position : 0;

    // Compute net position after this order.
    const int64_t delta = (side == 0) ? order_qty : -order_qty;  // 0=Buy, 1=Sell
    const int64_t new_net = net + delta;

    // Check absolute value against limit.
    const int64_t abs_new_net = (new_net < 0) ? -new_net : new_net;
    if (abs_new_net > limits_.max_position_qty) {
        return {false, RiskReasonCode::POSITION_LIMIT};
    }
    return {true, RiskReasonCode::OK};
}

// ---------------------------------------------------------------------------
// Check 2: Notional limit
// ---------------------------------------------------------------------------

RiskCheckResult PreTradeRiskChecker::notional_limit_check(
    int64_t price,
    int64_t qty) const noexcept {

    // notional = price × qty / 10^8 (both are × 10^8, so divide once).
    // Use 128-bit intermediate to avoid overflow.
    // Since we don't have __int128 universally, we compare differently:
    // price × qty ≤ max_notional × 10^8
    // Rearrange: (price / 10^8) × qty ≤ max_notional  — but loses precision.
    // Safe approach: check if price ≤ max_notional / qty (if qty > 0).
    if (qty <= 0 || price <= 0) {
        return {false, RiskReasonCode::NOTIONAL_LIMIT};
    }

    // Overflow-safe: if price > max_notional (already in same × 10^8 space),
    // then even 1 unit exceeds notional.
    // Full check: (price × qty) / 10^8 ≤ max_notional
    // Equivalent: price × qty ≤ max_notional × 10^8
    // We check: if (price > max_notional / qty) → overflow or limit breach.
    // max_notional is stored in × 10^8 space too; notional = price×qty/10^8.
    // So: price×qty/10^8 > max_notional → price×qty > max_notional×10^8
    //
    // Guard: use __int128 if available, else conservative comparison.
#if defined(__GNUC__) || defined(__clang__)
    __extension__ typedef __int128 int128_t;
    const int128_t notional = (int128_t)price * qty;
    const int128_t limit    = (int128_t)limits_.max_notional * 100'000'000LL;
    if (notional > limit) {
        return {false, RiskReasonCode::NOTIONAL_LIMIT};
    }
#else
    // Conservative fallback: just check price against notional limit.
    if (price > limits_.max_notional) {
        return {false, RiskReasonCode::NOTIONAL_LIMIT};
    }
#endif

    return {true, RiskReasonCode::OK};
}

// ---------------------------------------------------------------------------
// Check 3: Price sanity
// ---------------------------------------------------------------------------

RiskCheckResult PreTradeRiskChecker::price_sanity_check(
    int64_t order_price,
    int64_t best_bid,
    int64_t best_ask) const noexcept {

    if (best_bid <= 0 || best_ask <= 0) {
        // No quote available — allow through (market-open scenario).
        return {true, RiskReasonCode::OK};
    }

    const int64_t mid = (best_bid + best_ask) / 2;
    if (mid <= 0) {
        return {true, RiskReasonCode::OK};
    }

    // Band = mid ± (price_band_bps / 10000) × mid
    // = mid ± mid × price_band_bps / 10000
    const int64_t band = mid * limits_.price_band_bps / 10'000LL;
    const int64_t lower = mid - band;
    const int64_t upper = mid + band;

    if (order_price < lower || order_price > upper) {
        return {false, RiskReasonCode::PRICE_SANITY};
    }
    return {true, RiskReasonCode::OK};
}

// ---------------------------------------------------------------------------
// Check 4: Kill switch — HOT PATH. Reads atomic ONLY. Zero latency.
// ---------------------------------------------------------------------------

RiskCheckResult PreTradeRiskChecker::kill_switch_check() const noexcept {
    // Single atomic load — relaxed is fine since we only need to observe
    // a recent value, not enforce cross-thread ordering with other state.
    if (kill_switch_active_.load(std::memory_order_relaxed)) {
        return {false, RiskReasonCode::KILL_SWITCH};
    }
    return {true, RiskReasonCode::OK};
}

// ---------------------------------------------------------------------------
// Check 5: Drawdown circuit breaker — reads atomic int64_t.
// ---------------------------------------------------------------------------

RiskCheckResult PreTradeRiskChecker::drawdown_circuit_breaker() const noexcept {
    const int64_t pnl = intraday_pnl_.load(std::memory_order_relaxed);

    // pnl is negative when losing. Circuit breaker trips when loss
    // (magnitude) exceeds max_drawdown.
    if (pnl < 0 && (-pnl) >= limits_.max_drawdown) {
        return {false, RiskReasonCode::DRAWDOWN_BREACH};
    }
    return {true, RiskReasonCode::OK};
}

// ---------------------------------------------------------------------------
// Check 6: Self-trade prevention
// ---------------------------------------------------------------------------

RiskCheckResult PreTradeRiskChecker::self_trade_prevention(
    int64_t instrument_id,
    uint8_t side,
    int64_t price) const noexcept {

    const uint32_t count = open_order_count_.load(std::memory_order_acquire);
    const uint32_t n = (count < kMaxOpenOrdersForSTP) ? count
                                                       : static_cast<uint32_t>(kMaxOpenOrdersForSTP);

    for (uint32_t i = 0; i < n; ++i) {
        const OpenOrderEntry& oe = open_orders_[i];
        if (oe.order_id == 0) continue;
        if (oe.instrument_id != instrument_id) continue;

        // Self-trade occurs when the new order would match an existing one.
        // Buy order at price >= existing ask; Sell order at price <= existing bid.
        const bool new_is_buy  = (side == 0);
        const bool old_is_sell = (oe.side == 1);
        const bool old_is_buy  = (oe.side == 0);

        if (new_is_buy && old_is_sell && price >= oe.price) {
            return {false, RiskReasonCode::SELF_TRADE};
        }
        if (!new_is_buy && old_is_buy && price <= oe.price) {
            return {false, RiskReasonCode::SELF_TRADE};
        }
    }
    return {true, RiskReasonCode::OK};
}

// ---------------------------------------------------------------------------
// Composite check — runs all 6 in sequence. First failure short-circuits.
// ---------------------------------------------------------------------------

RiskCheckResult PreTradeRiskChecker::check_all(
    int64_t instrument_id,
    int64_t order_price,
    int64_t order_qty,
    uint8_t side,
    int64_t best_bid,
    int64_t best_ask) const noexcept {

    // Check ordering is deliberate: cheapest first.
    // 1. Kill switch — single atomic load (~1 ns).
    {
        auto r = kill_switch_check();
        if (!r.passed) return r;
    }
    // 2. Drawdown — single atomic load (~1 ns).
    {
        auto r = drawdown_circuit_breaker();
        if (!r.passed) return r;
    }
    // 3. Notional — arithmetic only (~5 ns).
    {
        auto r = notional_limit_check(order_price, order_qty);
        if (!r.passed) return r;
    }
    // 4. Price sanity — arithmetic only (~5 ns).
    {
        auto r = price_sanity_check(order_price, best_bid, best_ask);
        if (!r.passed) return r;
    }
    // 5. Position limit — shared memory linear scan (~20 ns for 1024 entries).
    {
        auto r = position_limit_check(instrument_id, order_qty, side);
        if (!r.passed) return r;
    }
    // 6. Self-trade prevention — open orders linear scan (~50 ns typical).
    {
        auto r = self_trade_prevention(instrument_id, side, order_price);
        if (!r.passed) return r;
    }

    return {true, RiskReasonCode::OK};
}

// ---------------------------------------------------------------------------
// Open order management (STP state)
// ---------------------------------------------------------------------------

bool PreTradeRiskChecker::register_open_order(const OpenOrderEntry& entry) noexcept {
    // Find empty slot (linear scan — table is sparse).
    for (std::size_t i = 0; i < kMaxOpenOrdersForSTP; ++i) {
        if (open_orders_[i].order_id == 0) {
            open_orders_[i] = entry;
            // Relaxed increment: count is approximate (used for scan bound).
            open_order_count_.fetch_add(1, std::memory_order_relaxed);
            return true;
        }
    }
    return false;  // Table full — should never happen in practice.
}

void PreTradeRiskChecker::remove_open_order(uint64_t order_id) noexcept {
    for (std::size_t i = 0; i < kMaxOpenOrdersForSTP; ++i) {
        if (open_orders_[i].order_id == order_id) {
            std::memset(&open_orders_[i], 0, sizeof(OpenOrderEntry));
            open_order_count_.fetch_sub(1, std::memory_order_relaxed);
            return;
        }
    }
}

// ---------------------------------------------------------------------------
// Shared memory position lookup
// ---------------------------------------------------------------------------

const PositionEntry* PreTradeRiskChecker::find_position(
    int64_t instrument_id) const noexcept {

    if (position_table_ == nullptr) return nullptr;

    const uint32_t count = position_table_->count;
    // Position entries begin immediately after the header (64-byte aligned).
    const auto* entries = reinterpret_cast<const PositionEntry*>(
        reinterpret_cast<const uint8_t*>(position_table_) + 64);

    for (uint32_t i = 0; i < count && i < kMaxPositions; ++i) {
        if (entries[i].instrument_id == instrument_id) {
            return &entries[i];
        }
    }
    return nullptr;
}

// ---------------------------------------------------------------------------
// Background thread: kill switch polling (every 1 ms)
//
// DESIGN: If Redis is unavailable, the kill switch STAYS ACTIVE (fail-safe).
// The hot path (kill_switch_check) can never be blocked — it reads only the
// atomic<bool> which is refreshed here, not inline.
// ---------------------------------------------------------------------------

void PreTradeRiskChecker::kill_switch_refresh_loop() noexcept {
#if defined(KRONOS_HAS_HIREDIS)
    redisContext* ctx = nullptr;
    uint64_t reconnect_attempts = 0;

    auto connect = [&]() -> bool {
        if (ctx != nullptr) {
            redisFree(ctx);
            ctx = nullptr;
        }
        struct timeval tv{0, 100'000};  // 100 ms connect timeout
        ctx = redisConnectWithTimeout(redis_host_, redis_port_, tv);
        if (ctx == nullptr || ctx->err) {
            // Failed — kill switch stays active.
            if (ctx) { redisFree(ctx); ctx = nullptr; }
            return false;
        }
        return true;
    };

    connect();

    while (!stop_threads_.load(std::memory_order_acquire)) {
        bool active = true;  // Default: fail-safe = active

        if (ctx != nullptr) {
            auto* reply = static_cast<redisReply*>(
                redisCommand(ctx, "GET %s", kill_switch_key_));
            if (reply != nullptr) {
                if (reply->type == REDIS_REPLY_STRING && reply->len > 0) {
                    active = (reply->str[0] == '1');
                } else {
                    // Key missing = kill switch OFF (normal operation).
                    active = false;
                }
                freeReplyObject(reply);
            } else {
                // Redis disconnected — reconnect next cycle.
                redisFree(ctx);
                ctx = nullptr;
                ++reconnect_attempts;
            }
        } else {
            // Try reconnecting every 10 cycles (~10 ms).
            if (reconnect_attempts % 10 == 0) {
                connect();
            }
            ++reconnect_attempts;
        }

        kill_switch_active_.store(active, std::memory_order_release);
        ::usleep(1'000);  // 1 ms polling interval
    }

    if (ctx != nullptr) {
        redisFree(ctx);
    }
#else
    // No hiredis: kill switch stays active — orders are blocked until
    // the system is properly configured with Redis.
    while (!stop_threads_.load(std::memory_order_acquire)) {
        kill_switch_active_.store(true, std::memory_order_release);
        ::usleep(1'000);
    }
#endif
}

// ---------------------------------------------------------------------------
// Background thread: drawdown P&L polling (every 1 ms)
// ---------------------------------------------------------------------------

void PreTradeRiskChecker::drawdown_refresh_loop() noexcept {
#if defined(KRONOS_HAS_HIREDIS)
    redisContext* ctx = nullptr;
    uint64_t reconnect_attempts = 0;

    auto connect = [&]() -> bool {
        if (ctx != nullptr) {
            redisFree(ctx);
            ctx = nullptr;
        }
        struct timeval tv{0, 100'000};
        ctx = redisConnectWithTimeout(redis_host_, redis_port_, tv);
        if (ctx == nullptr || ctx->err) {
            if (ctx) { redisFree(ctx); ctx = nullptr; }
            return false;
        }
        return true;
    };

    connect();

    while (!stop_threads_.load(std::memory_order_acquire)) {
        if (ctx != nullptr) {
            auto* reply = static_cast<redisReply*>(
                redisCommand(ctx, "GET %s", drawdown_key_));
            if (reply != nullptr) {
                if (reply->type == REDIS_REPLY_STRING && reply->len > 0) {
                    // P&L stored as integer (× 10^8) string in Redis.
                    const int64_t pnl = std::strtoll(reply->str, nullptr, 10);
                    intraday_pnl_.store(pnl, std::memory_order_release);
                }
                freeReplyObject(reply);
            } else {
                redisFree(ctx);
                ctx = nullptr;
                ++reconnect_attempts;
            }
        } else {
            if (reconnect_attempts % 10 == 0) {
                connect();
            }
            ++reconnect_attempts;
        }

        ::usleep(1'000);  // 1 ms polling interval
    }

    if (ctx != nullptr) {
        redisFree(ctx);
    }
#else
    // No hiredis: P&L stays at 0 — drawdown circuit breaker will not trip.
    while (!stop_threads_.load(std::memory_order_acquire)) {
        ::usleep(1'000);
    }
#endif
}

}  // namespace kronos::risk
