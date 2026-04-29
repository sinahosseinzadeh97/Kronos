// test_orderbook.cpp — Unit tests for OrderBook operations.

#include <catch2/catch_test_macros.hpp>
#include "orderbook/book.hpp"

using kronos::orderbook::OrderBook;
using kronos::orderbook::Side;

TEST_CASE("OrderBook: empty book returns zero for all queries", "[orderbook]") {
    OrderBook book;
    REQUIRE(book.best_bid() == 0);
    REQUIRE(book.best_ask() == 0);
    REQUIRE(book.mid_price() == 0);
    REQUIRE(book.spread_bps() == 0);
    REQUIRE(book.bid_count() == 0);
    REQUIRE(book.ask_count() == 0);
}

TEST_CASE("OrderBook: single bid and ask", "[orderbook]") {
    OrderBook book;
    int64_t bid = 10000 * 100000000LL;  // 10000.00000000
    int64_t ask = 10001 * 100000000LL;  // 10001.00000000

    REQUIRE(book.apply_update(Side::Bid, bid, 100, 5, 1));
    REQUIRE(book.apply_update(Side::Ask, ask, 200, 3, 2));

    REQUIRE(book.best_bid() == bid);
    REQUIRE(book.best_ask() == ask);
    REQUIRE(book.bid_count() == 1);
    REQUIRE(book.ask_count() == 1);
}

TEST_CASE("OrderBook: mid price calculation", "[orderbook]") {
    OrderBook book;
    int64_t bid = 10000 * 100000000LL;
    int64_t ask = 10002 * 100000000LL;

    book.apply_update(Side::Bid, bid, 100, 5, 1);
    book.apply_update(Side::Ask, ask, 200, 3, 2);

    // mid = (10000 + 10002) / 2 = 10001
    REQUIRE(book.mid_price() == 10001 * 100000000LL);
}

TEST_CASE("OrderBook: spread in basis points", "[orderbook]") {
    OrderBook book;
    int64_t bid = 10000 * 100000000LL;
    int64_t ask = 10010 * 100000000LL;

    book.apply_update(Side::Bid, bid, 100, 5, 1);
    book.apply_update(Side::Ask, ask, 200, 3, 2);

    // spread = (10010 - 10000) * 10000 / 10005 = 9.995.. ≈ 9
    int64_t spread = book.spread_bps();
    REQUIRE(spread >= 9);
    REQUIRE(spread <= 10);
}

TEST_CASE("OrderBook: bids sorted descending", "[orderbook]") {
    OrderBook book;

    // Insert in random order.
    book.apply_update(Side::Bid, 100 * 100000000LL, 10, 1, 1);
    book.apply_update(Side::Bid, 103 * 100000000LL, 30, 3, 3);
    book.apply_update(Side::Bid, 101 * 100000000LL, 20, 2, 2);
    book.apply_update(Side::Bid, 102 * 100000000LL, 25, 2, 4);

    REQUIRE(book.bid_count() == 4);
    const auto* bids = book.bids();
    REQUIRE(bids[0].price == 103 * 100000000LL);
    REQUIRE(bids[1].price == 102 * 100000000LL);
    REQUIRE(bids[2].price == 101 * 100000000LL);
    REQUIRE(bids[3].price == 100 * 100000000LL);
}

TEST_CASE("OrderBook: asks sorted ascending", "[orderbook]") {
    OrderBook book;

    book.apply_update(Side::Ask, 105 * 100000000LL, 10, 1, 1);
    book.apply_update(Side::Ask, 103 * 100000000LL, 30, 3, 3);
    book.apply_update(Side::Ask, 104 * 100000000LL, 20, 2, 2);

    REQUIRE(book.ask_count() == 3);
    const auto* asks = book.asks();
    REQUIRE(asks[0].price == 103 * 100000000LL);
    REQUIRE(asks[1].price == 104 * 100000000LL);
    REQUIRE(asks[2].price == 105 * 100000000LL);
}

TEST_CASE("OrderBook: update existing level", "[orderbook]") {
    OrderBook book;
    int64_t price = 100 * 100000000LL;

    book.apply_update(Side::Bid, price, 50, 3, 1);
    REQUIRE(book.bids()[0].size == 50);

    book.apply_update(Side::Bid, price, 75, 4, 2);
    REQUIRE(book.bid_count() == 1);  // No new level.
    REQUIRE(book.bids()[0].size == 75);
    REQUIRE(book.bids()[0].num_orders == 4);
    REQUIRE(book.bids()[0].last_update_seq == 2);
}

TEST_CASE("OrderBook: remove level with size=0", "[orderbook]") {
    OrderBook book;
    book.apply_update(Side::Bid, 100 * 100000000LL, 50, 3, 1);
    book.apply_update(Side::Bid, 99 * 100000000LL, 40, 2, 2);
    REQUIRE(book.bid_count() == 2);

    // Remove the top level.
    book.apply_update(Side::Bid, 100 * 100000000LL, 0, 0, 3);
    REQUIRE(book.bid_count() == 1);
    REQUIRE(book.best_bid() == 99 * 100000000LL);
}

TEST_CASE("OrderBook: remove nonexistent level returns false", "[orderbook]") {
    OrderBook book;
    REQUIRE_FALSE(book.apply_update(Side::Bid, 100 * 100000000LL, 0, 0, 1));
}

TEST_CASE("OrderBook: full book (20 levels)", "[orderbook]") {
    OrderBook book;

    // Fill 20 bid levels.
    for (int i = 0; i < 20; ++i) {
        int64_t price = (1000 - i) * 100000000LL;
        book.apply_update(Side::Bid, price, 100, 5, static_cast<uint64_t>(i));
    }

    REQUIRE(book.bid_count() == 20);
    REQUIRE(book.best_bid() == 1000 * 100000000LL);

    // Try to insert a level worse than the worst — should fail.
    REQUIRE_FALSE(book.apply_update(Side::Bid, 900 * 100000000LL, 50, 2, 30));
    REQUIRE(book.bid_count() == 20);

    // Insert a level better than the worst — should replace.
    REQUIRE(book.apply_update(Side::Bid, 995 * 100000000LL, 50, 2, 31));
    REQUIRE(book.bid_count() == 20);
}

TEST_CASE("OrderBook: clear resets the book", "[orderbook]") {
    OrderBook book;
    book.apply_update(Side::Bid, 100 * 100000000LL, 50, 3, 1);
    book.apply_update(Side::Ask, 101 * 100000000LL, 60, 4, 2);

    book.clear();
    REQUIRE(book.bid_count() == 0);
    REQUIRE(book.ask_count() == 0);
    REQUIRE(book.best_bid() == 0);
    REQUIRE(book.best_ask() == 0);
}
