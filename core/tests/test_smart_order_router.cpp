// test_smart_order_router.cpp — Unit tests for SmartOrderRouter.

#include <catch2/catch_test_macros.hpp>

#if defined(__clang__)
    #pragma clang diagnostic push
    #pragma clang diagnostic ignored "-Wunused-private-field"
#endif

#include "sor/smart_order_router.hpp"

#if defined(__clang__)
    #pragma clang diagnostic pop
#endif

#include <cstring>
#include <vector>

using namespace kronos::sor;

// ---------------------------------------------------------------------------
// Test logger: captures routing decisions.
// ---------------------------------------------------------------------------

struct SORLogContext {
    std::vector<RoutingDecision> decisions;
};

static void sor_test_logger(const RoutingDecision& d, void* ctx) noexcept {
    auto* sctx = static_cast<SORLogContext*>(ctx);
    sctx->decisions.push_back(d);
}

// ---------------------------------------------------------------------------
// Helper: create venue configs
// ---------------------------------------------------------------------------

static VenueConfig make_venue(uint8_t id, const char* name, int64_t fee,
                              int64_t rebate, bool enabled = true) {
    VenueConfig cfg{};
    std::strncpy(cfg.venue_name, name, sizeof(cfg.venue_name) - 1);
    cfg.venue_id = id;
    cfg.taker_fee_bps = fee;
    cfg.maker_rebate_bps = rebate;
    cfg.enabled = enabled;
    return cfg;
}

static VenueMarketState make_state(uint8_t id, int64_t bid, int64_t ask,
                                   int64_t bid_sz, int64_t ask_sz,
                                   int64_t fill_prob = 8000) {
    VenueMarketState s{};
    s.venue_id = id;
    s.best_bid = bid;
    s.best_ask = ask;
    s.available_bid_size = bid_sz;
    s.available_ask_size = ask_sz;
    s.fill_probability_bps = fill_prob;
    s.last_update_ns = 1000;
    return s;
}

// ---------------------------------------------------------------------------
// Layout assertions
// ---------------------------------------------------------------------------

TEST_CASE("SOR: VenueMarketState is 64 bytes", "[sor]") {
    STATIC_REQUIRE(sizeof(VenueMarketState) == 64);
    STATIC_REQUIRE(std::is_standard_layout_v<VenueMarketState>);
}

TEST_CASE("SOR: RoutingDecision is trivially copyable", "[sor]") {
    STATIC_REQUIRE(std::is_standard_layout_v<RoutingDecision>);
    STATIC_REQUIRE(std::is_trivially_copyable_v<RoutingDecision>);
}

// ---------------------------------------------------------------------------
// Basic routing
// ---------------------------------------------------------------------------

TEST_CASE("SOR: routes to single enabled venue", "[sor]") {
    SORLogContext ctx;
    VenueConfig cfgs[1] = {make_venue(0, "NYSE", 30, 20)};
    SmartOrderRouter router(cfgs, 1, sor_test_logger, &ctx);

    // Set market state: ask at 100, size 1000
    router.update_venue_state(
        make_state(0, 99'00000000LL, 100'00000000LL,
                   1000'00000000LL, 1000'00000000LL));

    // Buy at 100 → should route to venue 0
    uint8_t venue = router.route(42, 1001, 100'00000000LL, 50'00000000LL, 0);
    REQUIRE(venue == 0);
    REQUIRE(ctx.decisions.size() == 1);
    REQUIRE(ctx.decisions[0].selected_venue == 0);
}

TEST_CASE("SOR: routes to best-scoring venue among multiple", "[sor]") {
    SORLogContext ctx;
    VenueConfig cfgs[3] = {
        make_venue(0, "NYSE",   30, 20),
        make_venue(1, "NASDAQ", 25, 15),  // Lower fee → higher score
        make_venue(2, "BATS",   35, 25),
    };
    SmartOrderRouter router(cfgs, 3, sor_test_logger, &ctx);

    // All venues have same quote and size.
    for (uint8_t v = 0; v < 3; ++v) {
        router.update_venue_state(
            make_state(v, 99'00000000LL, 100'00000000LL,
                       500'00000000LL, 500'00000000LL, 9000));
    }

    // Buy at 100: NASDAQ should win (lowest fee).
    uint8_t venue = router.route(42, 1001, 100'00000000LL, 50'00000000LL, 0);
    REQUIRE(venue == 1);
}

TEST_CASE("SOR: skips disabled venues", "[sor]") {
    SORLogContext ctx;
    VenueConfig cfgs[2] = {
        make_venue(0, "NYSE", 30, 20, false),  // Disabled
        make_venue(1, "NASDAQ", 25, 15, true),
    };
    SmartOrderRouter router(cfgs, 2, sor_test_logger, &ctx);

    router.update_venue_state(
        make_state(0, 99'00000000LL, 100'00000000LL,
                   500'00000000LL, 500'00000000LL));
    router.update_venue_state(
        make_state(1, 99'00000000LL, 100'00000000LL,
                   500'00000000LL, 500'00000000LL));

    uint8_t venue = router.route(42, 1001, 100'00000000LL, 50'00000000LL, 0);
    REQUIRE(venue == 1);
}

// ---------------------------------------------------------------------------
// Eligibility
// ---------------------------------------------------------------------------

TEST_CASE("SOR: returns kMaxVenues when no venue eligible", "[sor]") {
    SORLogContext ctx;
    VenueConfig cfgs[1] = {make_venue(0, "NYSE", 30, 20)};
    SmartOrderRouter router(cfgs, 1, sor_test_logger, &ctx);

    // Ask at 110 but order price is 100 → venue not eligible for buy.
    router.update_venue_state(
        make_state(0, 95'00000000LL, 110'00000000LL,
                   500'00000000LL, 500'00000000LL));

    uint8_t venue = router.route(42, 1001, 100'00000000LL, 50'00000000LL, 0);
    REQUIRE(venue == kMaxVenues);
}

TEST_CASE("SOR: sell order checks bid side", "[sor]") {
    SORLogContext ctx;
    VenueConfig cfgs[1] = {make_venue(0, "NYSE", 30, 20)};
    SmartOrderRouter router(cfgs, 1, sor_test_logger, &ctx);

    // Bid at 100 → sell at 100 should be eligible.
    router.update_venue_state(
        make_state(0, 100'00000000LL, 101'00000000LL,
                   500'00000000LL, 500'00000000LL));

    uint8_t venue = router.route(42, 1001, 100'00000000LL, 50'00000000LL, 1);
    REQUIRE(venue == 0);
}

TEST_CASE("SOR: sell order ineligible when bid too low", "[sor]") {
    SORLogContext ctx;
    VenueConfig cfgs[1] = {make_venue(0, "NYSE", 30, 20)};
    SmartOrderRouter router(cfgs, 1, sor_test_logger, &ctx);

    // Bid at 90, sell limit at 100 → not eligible.
    router.update_venue_state(
        make_state(0, 90'00000000LL, 101'00000000LL,
                   500'00000000LL, 500'00000000LL));

    uint8_t venue = router.route(42, 1001, 100'00000000LL, 50'00000000LL, 1);
    REQUIRE(venue == kMaxVenues);
}

// ---------------------------------------------------------------------------
// Score breakdown
// ---------------------------------------------------------------------------

TEST_CASE("SOR: routing decision contains score breakdown", "[sor]") {
    SORLogContext ctx;
    VenueConfig cfgs[2] = {
        make_venue(0, "NYSE", 30, 20),
        make_venue(1, "NASDAQ", 25, 15),
    };
    SmartOrderRouter router(cfgs, 2, sor_test_logger, &ctx);

    for (uint8_t v = 0; v < 2; ++v) {
        router.update_venue_state(
            make_state(v, 99'00000000LL, 100'00000000LL,
                       500'00000000LL, 500'00000000LL, 9000));
    }

    router.route(42, 1001, 100'00000000LL, 50'00000000LL, 0);

    REQUIRE(ctx.decisions.size() == 1);
    const auto& d = ctx.decisions[0];
    REQUIRE(d.num_venues_scored == 2);

    // Both venues should be eligible.
    REQUIRE(d.scores[0].eligible);
    REQUIRE(d.scores[1].eligible);

    // Scores should be positive.
    REQUIRE(d.scores[0].net_score > 0);
    REQUIRE(d.scores[1].net_score > 0);

    // NASDAQ (lower fee) should have higher net score.
    REQUIRE(d.scores[1].net_score > d.scores[0].net_score);
}

// ---------------------------------------------------------------------------
// Venue state update
// ---------------------------------------------------------------------------

TEST_CASE("SOR: update_venue_state updates correctly", "[sor]") {
    SORLogContext ctx;
    VenueConfig cfgs[1] = {make_venue(0, "NYSE", 30, 20)};
    SmartOrderRouter router(cfgs, 1, sor_test_logger, &ctx);

    VenueMarketState state = make_state(0, 99'00000000LL, 100'00000000LL,
                                        500'00000000LL, 500'00000000LL);
    router.update_venue_state(state);

    REQUIRE(router.venue_state(0).best_bid == 99'00000000LL);
    REQUIRE(router.venue_state(0).best_ask == 100'00000000LL);
}

TEST_CASE("SOR: update_venue_state ignores invalid venue_id", "[sor]") {
    SORLogContext ctx;
    VenueConfig cfgs[1] = {make_venue(0, "NYSE", 30, 20)};
    SmartOrderRouter router(cfgs, 1, sor_test_logger, &ctx);

    VenueMarketState bad{};
    bad.venue_id = kMaxVenues;  // Invalid
    router.update_venue_state(bad);  // Should not crash
}

// ---------------------------------------------------------------------------
// Null logger
// ---------------------------------------------------------------------------

TEST_CASE("SOR: null logger does not crash", "[sor]") {
    VenueConfig cfgs[1] = {make_venue(0, "NYSE", 30, 20)};
    SmartOrderRouter router(cfgs, 1, nullptr, nullptr);

    router.update_venue_state(
        make_state(0, 99'00000000LL, 100'00000000LL,
                   500'00000000LL, 500'00000000LL));

    uint8_t venue = router.route(42, 1001, 100'00000000LL, 50'00000000LL, 0);
    REQUIRE(venue == 0);
}

// ---------------------------------------------------------------------------
// Fill probability affects scoring
// ---------------------------------------------------------------------------

TEST_CASE("SOR: higher fill probability wins over equal fees", "[sor]") {
    SORLogContext ctx;
    VenueConfig cfgs[2] = {
        make_venue(0, "NYSE",   30, 20),
        make_venue(1, "NASDAQ", 30, 20),  // Same fee
    };
    SmartOrderRouter router(cfgs, 2, sor_test_logger, &ctx);

    // NYSE: fill_prob = 5000 (50%), NASDAQ: fill_prob = 9000 (90%)
    router.update_venue_state(
        make_state(0, 99'00000000LL, 100'00000000LL,
                   500'00000000LL, 500'00000000LL, 5000));
    router.update_venue_state(
        make_state(1, 99'00000000LL, 100'00000000LL,
                   500'00000000LL, 500'00000000LL, 9000));

    uint8_t venue = router.route(42, 1001, 100'00000000LL, 50'00000000LL, 0);
    REQUIRE(venue == 1);  // NASDAQ has higher fill probability
}
