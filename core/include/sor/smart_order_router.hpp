// smart_order_router.hpp — Smart Order Router for Project Kronos.
//
// Routes orders across multiple venues for multi-listed instruments.
//
// Routing score = (available_size_at_price × fill_probability)
//                 - (taker_fee_bps × notional / 10000)
//
// All scores and routing decisions are logged with full breakdown
// via the SPSC log ring (async — never blocking the hot path).
//
// No dynamic allocation. Venue table is fixed at compile time.
// No float arithmetic — all calculations in integer × 10^8 space.

#pragma once

#include <array>
#include <atomic>
#include <cstdint>
#include <cstring>
#include <type_traits>

#include "ipc/spsc_ring.hpp"

namespace kronos::sor {

// ---------------------------------------------------------------------------
// Constants
// ---------------------------------------------------------------------------

inline constexpr uint8_t kMaxVenues = 8;

// ---------------------------------------------------------------------------
// Venue descriptor — static configuration loaded at startup.
// ---------------------------------------------------------------------------

struct VenueConfig {
    char     venue_name[16];   // Human-readable name (e.g. "NYSE", "NASDAQ")
    int64_t  taker_fee_bps;    // Taker fee in basis points × 10^4 (e.g. 30 = 0.30 bps)
    int64_t  maker_rebate_bps; // Maker rebate in basis points × 10^4
    uint8_t  venue_id;         // Index into venue table
    bool     enabled;          // False = skip this venue entirely
    uint8_t  _pad[6];
};

static_assert(std::is_trivially_copyable_v<VenueConfig>);
static_assert(std::is_standard_layout_v<VenueConfig>);

// ---------------------------------------------------------------------------
// Venue market state — updated by the market data feed (hot data).
// Maintained as a flat array, one entry per venue, cache-line padded.
// ---------------------------------------------------------------------------

struct alignas(64) VenueMarketState {
    int64_t  best_bid;             // × 10^8
    int64_t  best_ask;             // × 10^8
    int64_t  available_bid_size;   // × 10^8 at best bid
    int64_t  available_ask_size;   // × 10^8 at best ask
    int64_t  fill_probability_bps; // Historical fill probability 0–10000 bps
    uint64_t last_update_ns;       // Timestamp of last update
    uint8_t  venue_id;
    uint8_t  _pad[7];
};

static_assert(sizeof(VenueMarketState) == 64);
static_assert(std::is_standard_layout_v<VenueMarketState>);
static_assert(std::is_trivially_copyable_v<VenueMarketState>);

// ---------------------------------------------------------------------------
// Routing decision record — logged for every routing event.
// ---------------------------------------------------------------------------

struct RoutingDecision {
    uint64_t order_id;
    int64_t  instrument_id;
    int64_t  order_price;       // × 10^8
    int64_t  order_qty;         // × 10^8
    uint8_t  selected_venue;    // Venue with highest score
    uint8_t  side;              // 0=Buy, 1=Sell
    uint8_t  num_venues_scored; // How many venues were scored
    uint8_t  _pad[5];
    uint64_t decision_ns;       // Timestamp of routing decision

    // Per-venue score breakdown (for audit trail).
    struct VenueScore {
        int64_t  size_score;         // available_size × fill_prob / 10000
        int64_t  fee_penalty;        // taker_fee × notional / 10000
        int64_t  net_score;          // size_score - fee_penalty
        uint8_t  venue_id;
        bool     eligible;           // False if venue had no quote at price
        uint8_t  _pad[6];
    };

    VenueScore scores[kMaxVenues];
};

static_assert(std::is_standard_layout_v<RoutingDecision>);
static_assert(std::is_trivially_copyable_v<RoutingDecision>);

// ---------------------------------------------------------------------------
// SmartOrderRouter
// ---------------------------------------------------------------------------

inline constexpr std::size_t kSORLogRingCapacity = 4096;

using SORLoggerFn = void (*)(const RoutingDecision&, void* ctx) noexcept;

class SmartOrderRouter {
 public:
    explicit SmartOrderRouter(
        const VenueConfig* venue_configs,
        uint8_t            num_venues,
        SORLoggerFn        logger_fn,
        void*              logger_ctx) noexcept;

    ~SmartOrderRouter() noexcept = default;

    // Non-copyable, non-movable.
    SmartOrderRouter(const SmartOrderRouter&) = delete;
    SmartOrderRouter& operator=(const SmartOrderRouter&) = delete;

    /// Update market state for a venue (called by MD feed thread).
    void update_venue_state(const VenueMarketState& state) noexcept;

    /// Route an order. Returns the venue_id with the highest routing score.
    /// Returns kMaxVenues on failure (no eligible venue).
    /// Logs full score breakdown asynchronously.
    [[nodiscard]] uint8_t route(
        uint64_t order_id,
        int64_t  instrument_id,
        int64_t  order_price,
        int64_t  order_qty,
        uint8_t  side) noexcept;

    /// Direct access to per-venue market state (for inspection/debugging).
    [[nodiscard]] const VenueMarketState& venue_state(uint8_t venue_id) const noexcept {
        return venue_states_[venue_id];
    }

    [[nodiscard]] const VenueConfig& venue_config(uint8_t venue_id) const noexcept {
        return venue_configs_[venue_id];
    }

    [[nodiscard]] uint8_t num_venues() const noexcept { return num_venues_; }

 private:
    /// Compute routing score for one venue.
    /// score = (available_size_at_price × fill_probability_bps / 10000)
    ///         - (taker_fee_bps × notional / 10000)
    /// All arithmetic in int64 × 10^8. No float.
    [[nodiscard]] int64_t compute_score(
        const VenueMarketState& state,
        const VenueConfig&      cfg,
        int64_t                 order_price,
        int64_t                 order_qty,
        uint8_t                 side,
        RoutingDecision::VenueScore& score_out) const noexcept;

    alignas(64) VenueMarketState venue_states_[kMaxVenues];
    alignas(64) VenueConfig      venue_configs_[kMaxVenues];

    uint8_t     num_venues_;
    SORLoggerFn logger_fn_;
    void*       logger_ctx_;
    uint8_t     _pad[6];
};

}  // namespace kronos::sor
