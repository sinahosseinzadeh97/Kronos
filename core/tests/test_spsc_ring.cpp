// test_spsc_ring.cpp — Unit tests for SPSC ring buffer.

#include <catch2/catch_test_macros.hpp>
#include "ipc/spsc_ring.hpp"

#include <cstdint>
#include <thread>
#include <vector>

struct TestMsg {
    uint64_t seq;
    int64_t  value;
};

static_assert(std::is_standard_layout_v<TestMsg>);
static_assert(std::is_trivially_copyable_v<TestMsg>);

using TestRing = kronos::ipc::SpscRing<TestMsg, 1024>;  // 1024 slots

TEST_CASE("SpscRing: empty on construction", "[spsc]") {
    TestRing ring;
    REQUIRE(ring.empty());
    REQUIRE_FALSE(ring.full());
    REQUIRE(ring.size() == 0);
    REQUIRE(ring.capacity() == 1023);  // Capacity - 1 usable slots.
}

TEST_CASE("SpscRing: push and pop single element", "[spsc]") {
    TestRing ring;

    TestMsg in{42, 123456};
    REQUIRE(ring.push(in));
    REQUIRE_FALSE(ring.empty());
    REQUIRE(ring.size() == 1);

    TestMsg out{};
    REQUIRE(ring.pop(out));
    REQUIRE(out.seq == 42);
    REQUIRE(out.value == 123456);
    REQUIRE(ring.empty());
}

TEST_CASE("SpscRing: pop from empty returns false", "[spsc]") {
    TestRing ring;
    TestMsg out{};
    REQUIRE_FALSE(ring.pop(out));
}

TEST_CASE("SpscRing: push to full returns false", "[spsc]") {
    using SmallRing = kronos::ipc::SpscRing<TestMsg, 4>;  // 3 usable slots
    SmallRing ring;

    REQUIRE(ring.push(TestMsg{1, 10}));
    REQUIRE(ring.push(TestMsg{2, 20}));
    REQUIRE(ring.push(TestMsg{3, 30}));
    REQUIRE(ring.full());
    REQUIRE_FALSE(ring.push(TestMsg{4, 40}));  // Should fail.
}

TEST_CASE("SpscRing: FIFO ordering", "[spsc]") {
    TestRing ring;

    for (uint64_t i = 0; i < 100; ++i) {
        REQUIRE(ring.push(TestMsg{i, static_cast<int64_t>(i * 10)}));
    }

    for (uint64_t i = 0; i < 100; ++i) {
        TestMsg out{};
        REQUIRE(ring.pop(out));
        REQUIRE(out.seq == i);
        REQUIRE(out.value == static_cast<int64_t>(i * 10));
    }

    REQUIRE(ring.empty());
}

TEST_CASE("SpscRing: wrap around", "[spsc]") {
    using SmallRing = kronos::ipc::SpscRing<TestMsg, 8>;  // 7 usable slots
    SmallRing ring;

    // Fill and drain multiple times to exercise wrap-around.
    for (int round = 0; round < 10; ++round) {
        for (uint64_t i = 0; i < 7; ++i) {
            REQUIRE(ring.push(TestMsg{i + round * 100, 0}));
        }
        for (uint64_t i = 0; i < 7; ++i) {
            TestMsg out{};
            REQUIRE(ring.pop(out));
            REQUIRE(out.seq == i + round * 100);
        }
        REQUIRE(ring.empty());
    }
}

TEST_CASE("SpscRing: concurrent producer-consumer 1M messages", "[spsc]") {
    constexpr uint64_t kMessages = 1'000'000;
    auto* ring = new TestRing();

    std::thread producer([ring]() {
        for (uint64_t i = 0; i < kMessages; ++i) {
            while (!ring->push(TestMsg{i, static_cast<int64_t>(i)})) {
                // Spin until space available.
            }
        }
    });

    std::vector<uint64_t> received;
    received.reserve(kMessages);

    std::thread consumer([ring, &received]() {
        TestMsg msg{};
        while (received.size() < kMessages) {
            if (ring->pop(msg)) {
                received.push_back(msg.seq);
            }
        }
    });

    producer.join();
    consumer.join();

    // Verify all messages received in order.
    REQUIRE(received.size() == kMessages);
    for (uint64_t i = 0; i < kMessages; ++i) {
        REQUIRE(received[i] == i);
    }

    delete ring;
}
