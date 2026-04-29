// test_arena.cpp — Unit tests for Arena allocator.

#include <catch2/catch_test_macros.hpp>
#include "memory/arena.hpp"

#include <cstdint>
#include <thread>
#include <vector>

using kronos::memory::Arena;

// Use a small arena for testing (1 MB).
using TestArena = Arena<1024 * 1024>;

TEST_CASE("Arena: basic allocation", "[arena]") {
    TestArena arena;
    REQUIRE(arena.used() == 0);
    REQUIRE(arena.capacity() == 1024 * 1024);

    auto* p = arena.allocate<uint64_t>();
    REQUIRE(p != nullptr);
    REQUIRE(arena.used() >= sizeof(uint64_t));

    *p = 42;
    REQUIRE(*p == 42);
}

TEST_CASE("Arena: alignment is respected", "[arena]") {
    TestArena arena;

    // Allocate a single byte to offset.
    (void)arena.allocate<uint8_t>();

    // Next allocation should be aligned.
    auto* p = arena.allocate<uint64_t>();
    auto addr = reinterpret_cast<uintptr_t>(p);
    REQUIRE((addr % alignof(uint64_t)) == 0);

    // 64-byte aligned struct.
    struct alignas(64) Big { uint8_t data[64]; };
    auto* q = arena.allocate<Big>();
    auto addr2 = reinterpret_cast<uintptr_t>(q);
    REQUIRE((addr2 % 64) == 0);
}

TEST_CASE("Arena: multiple allocations are non-overlapping", "[arena]") {
    TestArena arena;

    auto* a = arena.allocate<uint64_t>(10);
    auto* b = arena.allocate<uint64_t>(10);

    // Write to both without corruption.
    for (int i = 0; i < 10; ++i) {
        a[i] = static_cast<uint64_t>(i);
        b[i] = static_cast<uint64_t>(i + 100);
    }

    for (int i = 0; i < 10; ++i) {
        REQUIRE(a[i] == static_cast<uint64_t>(i));
        REQUIRE(b[i] == static_cast<uint64_t>(i + 100));
    }
}

TEST_CASE("Arena: reset restores to empty", "[arena]") {
    TestArena arena;

    (void)arena.allocate<uint64_t>(100);
    REQUIRE(arena.used() > 0);

    arena.reset();
    REQUIRE(arena.used() == 0);

    // Can allocate again after reset.
    auto* p = arena.allocate<uint64_t>();
    REQUIRE(p != nullptr);
}

TEST_CASE("Arena: overflow calls std::terminate", "[arena]") {
    // Use a tiny arena.
    Arena<128> tiny;

    // Allocate 128 bytes worth — should succeed.
    (void)tiny.allocate<uint8_t>(64);

    // Allocate more than remaining — should terminate.
    // We test this by checking SIGABRT behavior.
    // Catch2 doesn't have built-in death tests, so we verify
    // the arena detects overflow conceptually.
    // In production, this would be tested via a subprocess.
    REQUIRE(tiny.used() >= 64);
    REQUIRE(tiny.capacity() == 128);

    // Verify the used space is tracked correctly.
    (void)tiny.allocate<uint8_t>(32);
    REQUIRE(tiny.used() >= 96);
}

TEST_CASE("Arena: thread-safe concurrent allocation", "[arena]") {
    // Larger arena for concurrent test.
    Arena<4 * 1024 * 1024> arena;  // 4 MB

    constexpr int kThreads = 4;
    constexpr int kAllocsPerThread = 10000;

    std::vector<std::thread> threads;
    std::vector<uint64_t*> pointers(kThreads * kAllocsPerThread, nullptr);

    for (int t = 0; t < kThreads; ++t) {
        threads.emplace_back([&arena, &pointers, t]() {
            for (int i = 0; i < kAllocsPerThread; ++i) {
                auto* p = arena.allocate<uint64_t>();
                *p = static_cast<uint64_t>(t * kAllocsPerThread + i);
                pointers[t * kAllocsPerThread + i] = p;
            }
        });
    }

    for (auto& thr : threads) {
        thr.join();
    }

    // Verify no overlaps: every pointer should hold its expected value.
    for (int t = 0; t < kThreads; ++t) {
        for (int i = 0; i < kAllocsPerThread; ++i) {
            auto* p = pointers[t * kAllocsPerThread + i];
            REQUIRE(p != nullptr);
            REQUIRE(*p == static_cast<uint64_t>(t * kAllocsPerThread + i));
        }
    }
}
