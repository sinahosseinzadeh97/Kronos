// arena.hpp — Lock-free bump-pointer arena allocator.
//
// Hot arena: 256 MB, Warm arena: 1 GB.
// O(1) allocation, O(1) reset. alignas(64) storage.
// Thread-safe via atomic offset. Calls std::abort() on overflow (never nullptr).

#pragma once

#include <atomic>
#include <cstddef>
#include <cstdint>
#include <cstdlib>
#include <new>
#include <type_traits>

namespace kronos::memory {

/// Compile-time-sized arena with bump-pointer allocation.
/// Storage is cache-line aligned. Thread-safe via atomic offset.
/// On overflow, calls std::abort() — never returns nullptr.
template <std::size_t CapacityBytes>
class Arena {
 public:
    Arena() noexcept : offset_{0} {}

    // Non-copyable, non-movable — arenas are pinned resources.
    Arena(const Arena&) = delete;
    Arena& operator=(const Arena&) = delete;
    Arena(Arena&&) = delete;
    Arena& operator=(Arena&&) = delete;

    /// Allocate space for `count` objects of type T.
    /// Returns a properly aligned pointer. Calls std::abort() on overflow.
    template <typename T>
    [[nodiscard]] T* allocate(std::size_t count = 1) noexcept {
        static_assert(std::is_trivially_destructible_v<T>,
                      "Arena types must be trivially destructible");

        const std::size_t align = alignof(T);
        const std::size_t bytes = sizeof(T) * count;

        // Atomic bump with alignment handling.
        std::size_t current = offset_.load(std::memory_order_relaxed);
        std::size_t aligned;
        std::size_t next;

        do {
            // Round up to required alignment.
            aligned = (current + align - 1) & ~(align - 1);
            next = aligned + bytes;

            if (next > CapacityBytes) [[unlikely]] {
                std::abort();
            }
        } while (!offset_.compare_exchange_weak(
            current, next, std::memory_order_acq_rel, std::memory_order_relaxed));

        return reinterpret_cast<T*>(&storage_[aligned]);
    }

    /// Reset the arena. O(1). Not thread-safe with concurrent allocations.
    void reset() noexcept {
        offset_.store(0, std::memory_order_release);
    }

    /// Bytes currently allocated.
    [[nodiscard]] std::size_t used() const noexcept {
        return offset_.load(std::memory_order_acquire);
    }

    /// Total capacity in bytes.
    [[nodiscard]] static constexpr std::size_t capacity() noexcept {
        return CapacityBytes;
    }

 private:
    alignas(64) std::uint8_t storage_[CapacityBytes];
    alignas(64) std::atomic<std::size_t> offset_;
};

// Verify standard-layout for IPC compatibility.
static_assert(std::is_standard_layout_v<Arena<64>>,
              "Arena must be standard-layout for IPC");

/// 256 MB arena for hot-path data (order book, ticks).
inline constexpr std::size_t kHotArenaSize = 256ULL * 1024 * 1024;

/// 1 GB arena for warm-path data (historical, signals).
inline constexpr std::size_t kWarmArenaSize = 1024ULL * 1024 * 1024;

// Type aliases for convenience. These are enormous — allocate on heap or mmap.
// Do NOT put them on the stack.
using HotArena = Arena<kHotArenaSize>;
using WarmArena = Arena<kWarmArenaSize>;

}  // namespace kronos::memory
