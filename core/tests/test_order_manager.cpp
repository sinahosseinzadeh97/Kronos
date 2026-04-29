// test_order_manager.cpp — Unit tests for OrderManager.
//
// NOTE: On Apple Silicon (ARM64), cntvct_el0 may not increment between
// back-to-back calls. Tests use distinct strategy_ids to ensure unique
// order IDs via the rdtsc() XOR strategy_id scheme.

#include <catch2/catch_test_macros.hpp>
#include "oms/order_manager.hpp"

#include <atomic>
#include <cstring>
#include <thread>
#include <vector>

using namespace kronos::oms;

struct TestLogContext {
    std::vector<OrderLogEntry> entries;
    std::atomic<uint32_t> count{0};
};

static void test_logger(const OrderLogEntry& entry, void* ctx) noexcept {
    auto* tctx = static_cast<TestLogContext*>(ctx);
    tctx->entries.push_back(entry);
    tctx->count.fetch_add(1, std::memory_order_relaxed);
}

static void wait_for_logs(TestLogContext& ctx, uint32_t expected, int max_ms = 200) {
    for (int i = 0; i < max_ms; ++i) {
        if (ctx.count.load(std::memory_order_relaxed) >= expected) return;
        std::this_thread::sleep_for(std::chrono::milliseconds(1));
    }
}

TEST_CASE("OMS: order_state_name strings", "[oms]") {
    REQUIRE(std::string_view(order_state_name(OrderState::PENDING)) == "PENDING");
    REQUIRE(std::string_view(order_state_name(OrderState::FILLED)) == "FILLED");
    REQUIRE(std::string_view(order_state_name(OrderState::REJECTED)) == "REJECTED");
}

TEST_CASE("OMS: OrderRecord layout", "[oms]") {
    STATIC_REQUIRE(sizeof(OrderRecord) == 128);
    STATIC_REQUIRE(std::is_standard_layout_v<OrderRecord>);
    STATIC_REQUIRE(std::is_trivially_copyable_v<OrderRecord>);
}

TEST_CASE("OMS: generate_order_id non-zero", "[oms]") {
    // Use different strategy IDs to guarantee different order IDs via XOR.
    const uint64_t id1 = OrderManager::generate_order_id(100);
    const uint64_t id2 = OrderManager::generate_order_id(200);
    REQUIRE(id1 != 0);
    REQUIRE(id2 != 0);
    // Different strategy_ids XOR same counter → different result.
    REQUIRE(id1 != id2);
}

TEST_CASE("OMS: create_order PENDING state", "[oms]") {
    TestLogContext ctx;
    OrderManager mgr(test_logger, &ctx);

    auto* rec = mgr.create_order(42, 1001, 5000'00000000LL, 100'00000000LL, Side::Buy, 0);
    REQUIRE(rec != nullptr);
    REQUIRE(rec->order_id != 0);
    REQUIRE(rec->strategy_id == 42);
    REQUIRE(rec->instrument_id == 1001);
    REQUIRE(rec->state == OrderState::PENDING);
    REQUIRE(rec->filled_qty == 0);
    REQUIRE(mgr.open_order_count() == 1);
}

TEST_CASE("OMS: full lifecycle PENDING->SENT->ACKED->FILLED", "[oms]") {
    TestLogContext ctx;
    OrderManager mgr(test_logger, &ctx);

    auto* rec = mgr.create_order(1, 1001, 5000'00000000LL, 100'00000000LL, Side::Buy, 0);
    REQUIRE(rec != nullptr);
    const uint64_t oid = rec->order_id;

    REQUIRE(mgr.mark_sent(oid));
    REQUIRE(rec->state == OrderState::SENT);

    REQUIRE(mgr.mark_acked(oid, 999));
    REQUIRE(rec->state == OrderState::ACKED);
    REQUIRE(rec->venue_order_id == 999);

    FillNotification fill{};
    fill.order_id = oid;
    fill.venue_order_id = 999;
    fill.fill_price = 5000'00000000LL;
    fill.fill_qty = 100'00000000LL;
    fill.fill_ns = 1234567890;
    fill.is_last_fill = true;

    REQUIRE(mgr.apply_fill(fill));
    REQUIRE(rec->state == OrderState::FILLED);
    REQUIRE(rec->filled_qty == 100'00000000LL);
}

TEST_CASE("OMS: partial fills and VWAP", "[oms]") {
    TestLogContext ctx;
    OrderManager mgr(test_logger, &ctx);

    auto* rec = mgr.create_order(1, 1001, 5000'00000000LL, 100'00000000LL, Side::Buy, 0);
    REQUIRE(rec != nullptr);
    const uint64_t oid = rec->order_id;
    REQUIRE(mgr.mark_sent(oid));
    REQUIRE(mgr.mark_acked(oid, 999));

    FillNotification f1{};
    f1.order_id = oid; f1.fill_price = 5000'00000000LL;
    f1.fill_qty = 40'00000000LL; f1.is_last_fill = false;
    REQUIRE(mgr.apply_fill(f1));
    REQUIRE(rec->state == OrderState::PARTIALLY_FILLED);

    FillNotification f2{};
    f2.order_id = oid; f2.fill_price = 5010'00000000LL;
    f2.fill_qty = 60'00000000LL; f2.is_last_fill = true;
    REQUIRE(mgr.apply_fill(f2));
    REQUIRE(rec->state == OrderState::FILLED);
    REQUIRE(rec->avg_fill_price == 5006'00000000LL);
}

TEST_CASE("OMS: cancel from non-terminal states", "[oms]") {
    TestLogContext ctx;
    OrderManager mgr(test_logger, &ctx);

    auto* rec = mgr.create_order(1, 1001, 100, 10, Side::Buy, 0);
    REQUIRE(rec != nullptr);
    REQUIRE(mgr.mark_cancelled(rec->order_id));
    REQUIRE(rec->state == OrderState::CANCELLED);
}

TEST_CASE("OMS: cancel terminal state fails", "[oms]") {
    TestLogContext ctx;
    OrderManager mgr(test_logger, &ctx);

    auto* rec = mgr.create_order(1, 1001, 100, 10, Side::Buy, 0);
    REQUIRE(rec != nullptr);
    REQUIRE(mgr.mark_rejected(rec->order_id));
    REQUIRE_FALSE(mgr.mark_cancelled(rec->order_id));
}

TEST_CASE("OMS: reject from PENDING/SENT only", "[oms]") {
    TestLogContext ctx;
    OrderManager mgr(test_logger, &ctx);

    // Use distinct strategy_ids so each create_order gets a unique order_id.
    auto* r1 = mgr.create_order(100, 1001, 100, 10, Side::Buy, 0);
    REQUIRE(r1 != nullptr);
    REQUIRE(mgr.mark_rejected(r1->order_id));

    auto* r2 = mgr.create_order(200, 1002, 100, 10, Side::Buy, 0);
    REQUIRE(r2 != nullptr);
    REQUIRE(mgr.mark_sent(r2->order_id));
    REQUIRE(mgr.mark_rejected(r2->order_id));

    auto* r3 = mgr.create_order(300, 1003, 100, 10, Side::Buy, 0);
    REQUIRE(r3 != nullptr);
    REQUIRE(mgr.mark_sent(r3->order_id));
    REQUIRE(mgr.mark_acked(r3->order_id, 42));
    REQUIRE_FALSE(mgr.mark_rejected(r3->order_id));
}

TEST_CASE("OMS: invalid transitions fail", "[oms]") {
    TestLogContext ctx;
    OrderManager mgr(test_logger, &ctx);

    auto* rec = mgr.create_order(1, 1001, 100, 10, Side::Buy, 0);
    REQUIRE(rec != nullptr);
    REQUIRE_FALSE(mgr.mark_acked(rec->order_id, 42));

    REQUIRE(mgr.mark_sent(rec->order_id));
    REQUIRE_FALSE(mgr.mark_sent(rec->order_id));

    FillNotification fill{};
    fill.order_id = rec->order_id;
    fill.fill_price = 100; fill.fill_qty = 10; fill.is_last_fill = true;
    REQUIRE_FALSE(mgr.apply_fill(fill));  // SENT, not ACKED
}

TEST_CASE("OMS: find existing and nonexistent orders", "[oms]") {
    TestLogContext ctx;
    OrderManager mgr(test_logger, &ctx);

    auto* rec = mgr.create_order(1, 1001, 100, 10, Side::Buy, 0);
    REQUIRE(rec != nullptr);
    REQUIRE(mgr.find(rec->order_id) != nullptr);
    REQUIRE(mgr.find(999999) == nullptr);
}

TEST_CASE("OMS: operations on nonexistent order_id fail", "[oms]") {
    TestLogContext ctx;
    OrderManager mgr(test_logger, &ctx);

    REQUIRE_FALSE(mgr.mark_sent(99999));
    REQUIRE_FALSE(mgr.mark_acked(99999, 42));
    REQUIRE_FALSE(mgr.mark_cancelled(99999));
    REQUIRE_FALSE(mgr.mark_rejected(99999));
}

TEST_CASE("OMS: for_each_open_order skips terminal", "[oms]") {
    TestLogContext ctx;
    OrderManager mgr(test_logger, &ctx);

    // Distinct strategy_ids to avoid order_id collisions on low-res counters.
    auto* r1 = mgr.create_order(100, 1001, 100, 10, Side::Buy, 0);
    REQUIRE(r1 != nullptr);
    auto* r2 = mgr.create_order(200, 1002, 200, 20, Side::Sell, 1);
    REQUIRE(r2 != nullptr);
    auto* r3 = mgr.create_order(300, 1003, 300, 30, Side::Buy, 0);
    REQUIRE(r3 != nullptr);
    REQUIRE(mgr.mark_rejected(r2->order_id));

    std::size_t count = 0;
    mgr.for_each_open_order([&](const OrderRecord&) { ++count; });
    REQUIRE(count == 2);
}

TEST_CASE("OMS: async logger captures transitions", "[oms]") {
    TestLogContext ctx;
    {
        OrderManager mgr(test_logger, &ctx);
        auto* rec = mgr.create_order(1, 1001, 100, 10, Side::Buy, 0);
        REQUIRE(rec != nullptr);
        REQUIRE(mgr.mark_sent(rec->order_id));
        REQUIRE(mgr.mark_acked(rec->order_id, 42));
        wait_for_logs(ctx, 3, 200);
    }
    // After destructor, drain thread flushes remaining logs.
    REQUIRE(ctx.count.load() >= 3);
}

TEST_CASE("OMS: null logger does not crash", "[oms]") {
    OrderManager mgr(nullptr, nullptr);
    auto* rec = mgr.create_order(1, 1001, 100, 10, Side::Buy, 0);
    REQUIRE(rec != nullptr);
    REQUIRE(mgr.mark_sent(rec->order_id));
}
