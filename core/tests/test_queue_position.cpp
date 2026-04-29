// test_queue_position.cpp — Unit tests for queue position estimation.

#include <catch2/catch_test_macros.hpp>
#include "orderbook/book.hpp"

using kronos::orderbook::OrderBook;
using kronos::orderbook::Side;

TEST_CASE("QueuePosition: estimate at best bid", "[queue]") {
    OrderBook book;
    int64_t price = 10000 * 100000000LL;

    book.apply_update(Side::Bid, price, 500, 10, 1);

    auto est = book.estimate_queue_position(
        /*order_id=*/1, Side::Bid, price,
        /*qty_ahead=*/200, /*timestamp_ns=*/1000000);

    REQUIRE(est.order_id == 1);
    REQUIRE(est.price == price);
    REQUIRE(est.total_level_size == 500);
    REQUIRE(est.estimated_ahead == 200);
    REQUIRE(est.confidence_bps > 0);
    REQUIRE(est.confidence_bps <= 10000);
    REQUIRE(est.timestamp_ns == 1000000);
}

TEST_CASE("QueuePosition: estimate at best ask", "[queue]") {
    OrderBook book;
    int64_t price = 10001 * 100000000LL;

    book.apply_update(Side::Ask, price, 300, 8, 1);

    auto est = book.estimate_queue_position(
        /*order_id=*/2, Side::Ask, price,
        /*qty_ahead=*/150, /*timestamp_ns=*/2000000);

    REQUIRE(est.order_id == 2);
    REQUIRE(est.side == Side::Ask);
    REQUIRE(est.price == price);
    REQUIRE(est.total_level_size == 300);
    REQUIRE(est.estimated_ahead == 150);
}

TEST_CASE("QueuePosition: nonexistent price returns zero", "[queue]") {
    OrderBook book;
    book.apply_update(Side::Bid, 100 * 100000000LL, 200, 5, 1);

    // Ask for a price that doesn't exist.
    auto est = book.estimate_queue_position(
        /*order_id=*/3, Side::Bid, 999 * 100000000LL,
        /*qty_ahead=*/50, /*timestamp_ns=*/3000000);

    REQUIRE(est.total_level_size == 0);
    REQUIRE(est.estimated_ahead == 0);
    REQUIRE(est.confidence_bps == 0);
}

TEST_CASE("QueuePosition: qty_ahead clamped to level size", "[queue]") {
    OrderBook book;
    int64_t price = 50 * 100000000LL;

    book.apply_update(Side::Bid, price, 100, 5, 1);

    // Request qty_ahead > total level size.
    auto est = book.estimate_queue_position(
        /*order_id=*/4, Side::Bid, price,
        /*qty_ahead=*/9999, /*timestamp_ns=*/4000000);

    // Should be clamped to total_level_size.
    REQUIRE(est.estimated_ahead == 100);
    REQUIRE(est.total_level_size == 100);
}

TEST_CASE("QueuePosition: confidence increases with more orders", "[queue]") {
    OrderBook book;
    int64_t price1 = 100 * 100000000LL;
    int64_t price2 = 99 * 100000000LL;

    // Few orders → lower confidence.
    book.apply_update(Side::Bid, price1, 100, 2, 1);
    // Many orders → higher confidence.
    book.apply_update(Side::Bid, price2, 100, 15, 2);

    auto est1 = book.estimate_queue_position(1, Side::Bid, price1, 50, 0);
    auto est2 = book.estimate_queue_position(2, Side::Bid, price2, 50, 0);

    REQUIRE(est2.confidence_bps >= est1.confidence_bps);
}

TEST_CASE("QueuePosition: empty book returns zero for everything", "[queue]") {
    OrderBook book;

    auto est = book.estimate_queue_position(
        /*order_id=*/5, Side::Bid, 100 * 100000000LL,
        /*qty_ahead=*/50, /*timestamp_ns=*/5000000);

    REQUIRE(est.total_level_size == 0);
    REQUIRE(est.estimated_ahead == 0);
    REQUIRE(est.confidence_bps == 0);
}
