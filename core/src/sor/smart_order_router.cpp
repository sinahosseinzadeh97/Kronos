// smart_order_router.cpp — Implementation of SmartOrderRouter for Project Kronos.
//
// Routing score formula (integer arithmetic, no float):
//   score = (available_size_at_price × fill_probability_bps / 10000)
//           - (taker_fee_bps × notional / 10000 / 10^8)
//
// All intermediate values are in int64 × 10^8 space.
// Uses __int128 for intermediate multiplications to prevent overflow.
//
// Every routing decision is logged with full per-venue score breakdown
// via a fire-and-forget push to logger_fn_ (called directly, not via ring,
// since the SOR is already off the critical-path in typical deployments).

#if defined(__clang__)
    #pragma clang diagnostic push
    #pragma clang diagnostic ignored "-Wunused-private-field"
#endif

#include "sor/smart_order_router.hpp"

#if defined(__clang__)
    #pragma clang diagnostic pop
#endif

#include <cstring>
#include <limits>

namespace kronos::sor {

// ---------------------------------------------------------------------------
// Construction
// ---------------------------------------------------------------------------

SmartOrderRouter::SmartOrderRouter(
    const VenueConfig* venue_configs,
    uint8_t            num_venues,
    SORLoggerFn        logger_fn,
    void*              logger_ctx) noexcept
    : num_venues_{num_venues},
      logger_fn_{logger_fn},
      logger_ctx_{logger_ctx} {

    // Copy venue configs and zero market states.
    std::memset(venue_states_, 0, sizeof(venue_states_));
    std::memset(venue_configs_, 0, sizeof(venue_configs_));

    const uint8_t n = (num_venues_ < kMaxVenues) ? num_venues_ : kMaxVenues;
    for (uint8_t i = 0; i < n; ++i) {
        venue_configs_[i] = venue_configs[i];
    }
}

// ---------------------------------------------------------------------------
// Update venue market state (called by MD feed, not on order hot path)
// ---------------------------------------------------------------------------

void SmartOrderRouter::update_venue_state(const VenueMarketState& state) noexcept {
    const uint8_t vid = state.venue_id;
    if (vid >= kMaxVenues) [[unlikely]] return;
    venue_states_[vid] = state;
}

// ---------------------------------------------------------------------------
// Core routing
// ---------------------------------------------------------------------------

uint8_t SmartOrderRouter::route(
    uint64_t order_id,
    int64_t  instrument_id,
    int64_t  order_price,
    int64_t  order_qty,
    uint8_t  side) noexcept {

    RoutingDecision decision{};
    decision.order_id        = order_id;
    decision.instrument_id   = instrument_id;
    decision.order_price     = order_price;
    decision.order_qty       = order_qty;
    decision.side            = side;
    decision.selected_venue  = kMaxVenues;  // Sentinel: no venue

    int64_t best_score = std::numeric_limits<int64_t>::min();
    uint8_t best_venue = kMaxVenues;
    uint8_t venues_scored = 0;

    for (uint8_t v = 0; v < num_venues_ && v < kMaxVenues; ++v) {
        const VenueConfig& cfg = venue_configs_[v];
        if (!cfg.enabled) continue;

        const VenueMarketState& state = venue_states_[v];

        RoutingDecision::VenueScore& vscore = decision.scores[v];
        vscore.venue_id = v;

        const int64_t score = compute_score(
            state, cfg, order_price, order_qty, side, vscore);

        if (vscore.eligible) {
            ++venues_scored;
            if (score > best_score) {
                best_score = score;
                best_venue = v;
            }
        }
    }

    decision.selected_venue    = best_venue;
    decision.num_venues_scored = venues_scored;
    decision.decision_ns       = 0;  // Caller may fill if timing needed.

    // Log routing decision (async/non-blocking via caller's logger).
    if (logger_fn_ != nullptr) {
        logger_fn_(decision, logger_ctx_);
    }

    return best_venue;
}

// ---------------------------------------------------------------------------
// Score computation for one venue
//
// score = (available_size_at_price × fill_probability_bps / 10000)
//         - (taker_fee_bps × notional / 10000)
//
// All values in × 10^8 except bps values (which are plain integers).
// Use __int128 for products to avoid overflow.
// ---------------------------------------------------------------------------

int64_t SmartOrderRouter::compute_score(
    const VenueMarketState&      state,
    const VenueConfig&           cfg,
    int64_t                      order_price,
    int64_t                      order_qty,
    uint8_t                      side,
    RoutingDecision::VenueScore& score_out) const noexcept {

    // Determine which side of the book the order interacts with.
    const int64_t available = (side == 0)  // Buy → check ask side
        ? state.available_ask_size
        : state.available_bid_size;

    const int64_t venue_price = (side == 0) ? state.best_ask : state.best_bid;

    // Eligibility: venue must have a quote at or better than order price.
    // Buy order: venue best_ask <= order_price (can fill at ask or better).
    // Sell order: venue best_bid >= order_price.
    bool eligible = false;
    if (side == 0) {
        eligible = (venue_price > 0 && venue_price <= order_price);
    } else {
        eligible = (venue_price > 0 && venue_price >= order_price);
    }

    score_out.eligible = eligible;

    if (!eligible) {
        score_out.size_score   = 0;
        score_out.fee_penalty  = 0;
        score_out.net_score    = std::numeric_limits<int64_t>::min();
        return score_out.net_score;
    }

    // Size score: min(available, order_qty) × fill_probability_bps / 10000
    const int64_t effective_size = (available < order_qty) ? available : order_qty;

#if defined(__GNUC__) || defined(__clang__)
    __extension__ typedef __int128 int128_t;
    const int64_t size_score = static_cast<int64_t>(
        (int128_t)effective_size * state.fill_probability_bps / 10'000LL);

    // Fee penalty: taker_fee_bps × notional / 10000
    // notional = order_price × order_qty / 10^8
    const int64_t notional = static_cast<int64_t>(
        (int128_t)order_price * order_qty / 100'000'000LL);
    const int64_t fee_penalty = static_cast<int64_t>(
        (int128_t)cfg.taker_fee_bps * notional / 10'000LL);
#else
    // Fallback (may lose precision for very large orders).
    const int64_t size_score  = (effective_size / 10'000LL) * state.fill_probability_bps;
    const int64_t notional    = (order_price / 100'000'000LL) * order_qty;
    const int64_t fee_penalty = (cfg.taker_fee_bps * notional) / 10'000LL;
#endif

    const int64_t net_score = size_score - fee_penalty;

    score_out.size_score  = size_score;
    score_out.fee_penalty = fee_penalty;
    score_out.net_score   = net_score;

    return net_score;
}

}  // namespace kronos::sor
