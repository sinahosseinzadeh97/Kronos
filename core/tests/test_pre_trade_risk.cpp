// test_pre_trade_risk.cpp — Unit tests for PreTradeRiskChecker.
//
// NOTE: Tests run WITHOUT hiredis (no KRONOS_HAS_HIREDIS defined).
// Background threads are stubbed — kill switch stays active by default.
// We test the hot-path risk checks directly against the atomic state.

#include <catch2/catch_test_macros.hpp>

#if defined(__clang__)
    #pragma clang diagnostic push
    #pragma clang diagnostic ignored "-Wunused-private-field"
#endif

#include "oms/pre_trade_risk.hpp"

#if defined(__clang__)
    #pragma clang diagnostic pop
#endif

#include <cstring>
#include <cstdint>

using namespace kronos::risk;

// ---------------------------------------------------------------------------
// Helpers: build a mock position table in a stack buffer.
// ---------------------------------------------------------------------------

struct MockPositionTable {
    PositionTableHeader header;
    PositionEntry       entries[4];
};
static_assert(sizeof(PositionTableHeader) == 64);

static MockPositionTable make_position_table() {
    MockPositionTable t{};
    t.header.count = 2;

    t.entries[0].instrument_id = 1001;
    t.entries[0].net_position  = 50'00000000LL;  // long 50
    t.entries[0].avg_price     = 100'00000000LL;

    t.entries[1].instrument_id = 1002;
    t.entries[1].net_position  = -30'00000000LL;  // short 30
    t.entries[1].avg_price     = 200'00000000LL;

    return t;
}

static RiskLimits default_limits() {
    RiskLimits lim{};
    lim.max_position_qty   = 100'00000000LL;    // max 100 units
    lim.max_notional       = 1'000'000'00000000LL; // 1M notional
    lim.price_band_bps     = 500;                // 5%
    lim.max_drawdown       = 50'000'00000000LL;  // 50K drawdown
    lim.drawdown_check_bps = 500;
    return lim;
}

// ---------------------------------------------------------------------------
// reason name
// ---------------------------------------------------------------------------

TEST_CASE("Risk: risk_reason_name strings", "[risk]") {
    REQUIRE(std::string_view(risk_reason_name(RiskReasonCode::OK)) == "OK");
    REQUIRE(std::string_view(risk_reason_name(RiskReasonCode::KILL_SWITCH)) == "KILL_SWITCH");
    REQUIRE(std::string_view(risk_reason_name(RiskReasonCode::SELF_TRADE)) == "SELF_TRADE");
}

// ---------------------------------------------------------------------------
// Layout assertions
// ---------------------------------------------------------------------------

TEST_CASE("Risk: RiskCheckResult is 2 bytes", "[risk]") {
    STATIC_REQUIRE(sizeof(RiskCheckResult) == 2);
    STATIC_REQUIRE(std::is_trivially_copyable_v<RiskCheckResult>);
}

TEST_CASE("Risk: PositionEntry is 64 bytes", "[risk]") {
    STATIC_REQUIRE(sizeof(PositionEntry) == 64);
    STATIC_REQUIRE(std::is_standard_layout_v<PositionEntry>);
}

// ---------------------------------------------------------------------------
// Check 1: Position limit
// ---------------------------------------------------------------------------

TEST_CASE("Risk: position_limit_check passes within limit", "[risk]") {
    auto pt = make_position_table();
    auto lim = default_limits();
    PreTradeRiskChecker checker(&pt, lim, "127.0.0.1", 6379);

    // Instrument 1001 has net +50. Buy 40 → net +90 (< 100 limit).
    auto r = checker.position_limit_check(1001, 40'00000000LL, 0);
    REQUIRE(r.passed);
}

TEST_CASE("Risk: position_limit_check fails over limit", "[risk]") {
    auto pt = make_position_table();
    auto lim = default_limits();
    PreTradeRiskChecker checker(&pt, lim, "127.0.0.1", 6379);

    // Instrument 1001 has net +50. Buy 60 → net +110 (> 100 limit).
    auto r = checker.position_limit_check(1001, 60'00000000LL, 0);
    REQUIRE_FALSE(r.passed);
    REQUIRE(r.reason_code == RiskReasonCode::POSITION_LIMIT);
}

TEST_CASE("Risk: position_limit_check handles unknown instrument", "[risk]") {
    auto pt = make_position_table();
    auto lim = default_limits();
    PreTradeRiskChecker checker(&pt, lim, "127.0.0.1", 6379);

    // Unknown instrument → net position = 0. Buy 90 → net 90 (< 100).
    auto r = checker.position_limit_check(9999, 90'00000000LL, 0);
    REQUIRE(r.passed);
}

// ---------------------------------------------------------------------------
// Check 2: Notional limit
// ---------------------------------------------------------------------------

TEST_CASE("Risk: notional_limit_check passes within limit", "[risk]") {
    auto pt = make_position_table();
    auto lim = default_limits();
    PreTradeRiskChecker checker(&pt, lim, "127.0.0.1", 6379);

    // price=100, qty=100 → notional = 10,000 (well under 1M).
    auto r = checker.notional_limit_check(100'00000000LL, 100'00000000LL);
    REQUIRE(r.passed);
}

TEST_CASE("Risk: notional_limit_check fails over limit", "[risk]") {
    auto pt = make_position_table();
    RiskLimits lim = default_limits();
    lim.max_notional = 1000'00000000LL;  // 1000 notional max
    PreTradeRiskChecker checker(&pt, lim, "127.0.0.1", 6379);

    // price=500, qty=500 → notional = 250,000 (> 1000).
    auto r = checker.notional_limit_check(500'00000000LL, 500'00000000LL);
    REQUIRE_FALSE(r.passed);
    REQUIRE(r.reason_code == RiskReasonCode::NOTIONAL_LIMIT);
}

TEST_CASE("Risk: notional_limit_check rejects zero qty", "[risk]") {
    auto pt = make_position_table();
    auto lim = default_limits();
    PreTradeRiskChecker checker(&pt, lim, "127.0.0.1", 6379);

    auto r = checker.notional_limit_check(100'00000000LL, 0);
    REQUIRE_FALSE(r.passed);
}

// ---------------------------------------------------------------------------
// Check 3: Price sanity
// ---------------------------------------------------------------------------

TEST_CASE("Risk: price_sanity_check passes within band", "[risk]") {
    auto pt = make_position_table();
    auto lim = default_limits();
    PreTradeRiskChecker checker(&pt, lim, "127.0.0.1", 6379);

    int64_t bid = 100'00000000LL;
    int64_t ask = 100'20000000LL;
    // Mid ~100.10, 5% band → 95.10 to 105.10.
    auto r = checker.price_sanity_check(100'10000000LL, bid, ask);
    REQUIRE(r.passed);
}

TEST_CASE("Risk: price_sanity_check fails outside band", "[risk]") {
    auto pt = make_position_table();
    auto lim = default_limits();
    PreTradeRiskChecker checker(&pt, lim, "127.0.0.1", 6379);

    int64_t bid = 100'00000000LL;
    int64_t ask = 100'20000000LL;
    // Mid ~100.10, 5% band → lower ~95.10. Price=90 is outside.
    auto r = checker.price_sanity_check(90'00000000LL, bid, ask);
    REQUIRE_FALSE(r.passed);
    REQUIRE(r.reason_code == RiskReasonCode::PRICE_SANITY);
}

TEST_CASE("Risk: price_sanity_check passes when no quotes", "[risk]") {
    auto pt = make_position_table();
    auto lim = default_limits();
    PreTradeRiskChecker checker(&pt, lim, "127.0.0.1", 6379);

    auto r = checker.price_sanity_check(100'00000000LL, 0, 0);
    REQUIRE(r.passed);
}

// ---------------------------------------------------------------------------
// Check 4: Kill switch (hot path — atomic read only)
// ---------------------------------------------------------------------------

TEST_CASE("Risk: kill_switch_check reads atomic (starts active/fail-safe)", "[risk]") {
    auto pt = make_position_table();
    auto lim = default_limits();
    // Without hiredis, kill switch stays active (fail-safe).
    PreTradeRiskChecker checker(&pt, lim, "127.0.0.1", 6379);

    // The kill switch starts active → should fail.
    auto r = checker.kill_switch_check();
    REQUIRE_FALSE(r.passed);
    REQUIRE(r.reason_code == RiskReasonCode::KILL_SWITCH);
    REQUIRE(checker.is_kill_switch_active());
}

// ---------------------------------------------------------------------------
// Check 5: Drawdown circuit breaker
// ---------------------------------------------------------------------------

TEST_CASE("Risk: drawdown_circuit_breaker passes when PnL >= 0", "[risk]") {
    auto pt = make_position_table();
    auto lim = default_limits();
    PreTradeRiskChecker checker(&pt, lim, "127.0.0.1", 6379);

    // Default intraday_pnl_ = 0 → no drawdown breach.
    auto r = checker.drawdown_circuit_breaker();
    REQUIRE(r.passed);
}

// ---------------------------------------------------------------------------
// Check 6: Self-trade prevention
// ---------------------------------------------------------------------------

TEST_CASE("Risk: self_trade_prevention passes with no open orders", "[risk]") {
    auto pt = make_position_table();
    auto lim = default_limits();
    PreTradeRiskChecker checker(&pt, lim, "127.0.0.1", 6379);

    auto r = checker.self_trade_prevention(1001, 0, 100'00000000LL);
    REQUIRE(r.passed);
}

TEST_CASE("Risk: self_trade_prevention detects crossing order", "[risk]") {
    auto pt = make_position_table();
    auto lim = default_limits();
    PreTradeRiskChecker checker(&pt, lim, "127.0.0.1", 6379);

    // Register a sell at 100.
    OpenOrderEntry sell{};
    sell.order_id = 1;
    sell.instrument_id = 1001;
    sell.price = 100'00000000LL;
    sell.qty = 10'00000000LL;
    sell.side = 1;  // Sell
    REQUIRE(checker.register_open_order(sell));

    // Buy at 100 on same instrument → self-trade.
    auto r = checker.self_trade_prevention(1001, 0, 100'00000000LL);
    REQUIRE_FALSE(r.passed);
    REQUIRE(r.reason_code == RiskReasonCode::SELF_TRADE);
}

TEST_CASE("Risk: self_trade_prevention passes after removal", "[risk]") {
    auto pt = make_position_table();
    auto lim = default_limits();
    PreTradeRiskChecker checker(&pt, lim, "127.0.0.1", 6379);

    OpenOrderEntry sell{};
    sell.order_id = 1;
    sell.instrument_id = 1001;
    sell.price = 100'00000000LL;
    sell.qty = 10'00000000LL;
    sell.side = 1;
    checker.register_open_order(sell);
    checker.remove_open_order(1);

    auto r = checker.self_trade_prevention(1001, 0, 100'00000000LL);
    REQUIRE(r.passed);
}

TEST_CASE("Risk: self_trade_prevention no cross with different instrument", "[risk]") {
    auto pt = make_position_table();
    auto lim = default_limits();
    PreTradeRiskChecker checker(&pt, lim, "127.0.0.1", 6379);

    OpenOrderEntry sell{};
    sell.order_id = 1;
    sell.instrument_id = 1001;
    sell.price = 100'00000000LL;
    sell.qty = 10'00000000LL;
    sell.side = 1;
    checker.register_open_order(sell);

    // Buy on different instrument → OK.
    auto r = checker.self_trade_prevention(9999, 0, 100'00000000LL);
    REQUIRE(r.passed);
}
