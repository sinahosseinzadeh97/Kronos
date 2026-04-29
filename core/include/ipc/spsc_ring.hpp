// spsc_ring.hpp — Lock-free Single-Producer Single-Consumer ring buffer.
//
// Template on element type T and Capacity (must be power of 2).
// Cache-line padding between producer and consumer indices to prevent
// false sharing. Uses acquire/release memory ordering — no seq_cst.
// No dynamic allocation. No mutex. No exceptions.

#pragma once

#include <atomic>
#include <cstddef>
#include <cstdint>
#include <new>
#include <type_traits>

namespace kronos::ipc {

/// Lock-free SPSC ring buffer.
///
/// T must be standard-layout and trivially copyable (for IPC safety).
/// Capacity must be a power of 2 (enforced at compile time).
///
/// Memory layout ensures head_ and tail_ are on separate cache lines
/// to eliminate false sharing between producer and consumer.
template <typename T, std::size_t Capacity>
class SpscRing {
    static_assert((Capacity & (Capacity - 1)) == 0,
                  "SpscRing capacity must be a power of 2");
    static_assert(Capacity > 0,
                  "SpscRing capacity must be greater than 0");
    static_assert(std::is_standard_layout_v<T>,
                  "SpscRing element type must be standard-layout for IPC");
    static_assert(std::is_trivially_copyable_v<T>,
                  "SpscRing element type must be trivially copyable");

 public:
    SpscRing() noexcept : head_{0}, tail_{0} {}

    // Non-copyable, non-movable.
    SpscRing(const SpscRing&) = delete;
    SpscRing& operator=(const SpscRing&) = delete;
    SpscRing(SpscRing&&) = delete;
    SpscRing& operator=(SpscRing&&) = delete;

    /// Push an element. Returns false if the buffer is full.
    /// Called by producer only.
    bool push(const T& item) noexcept {
        const std::size_t head = head_.load(std::memory_order_relaxed);
        const std::size_t next = (head + 1) & kMask;

        // Check if full: next write position == current read position.
        if (next == tail_.load(std::memory_order_acquire)) [[unlikely]] {
            return false;
        }

        buffer_[head] = item;

        // Release: ensure the item write is visible before head advances.
        head_.store(next, std::memory_order_release);
        return true;
    }

    /// Pop an element. Returns false if the buffer is empty.
    /// Called by consumer only.
    bool pop(T& item) noexcept {
        const std::size_t tail = tail_.load(std::memory_order_relaxed);

        // Check if empty: read position == current write position.
        if (tail == head_.load(std::memory_order_acquire)) [[unlikely]] {
            return false;
        }

        item = buffer_[tail];

        const std::size_t next = (tail + 1) & kMask;
        // Release: ensure the item read is complete before tail advances.
        tail_.store(next, std::memory_order_release);
        return true;
    }

    /// Number of elements currently in the buffer. Approximate under concurrency.
    [[nodiscard]] std::size_t size() const noexcept {
        const std::size_t head = head_.load(std::memory_order_acquire);
        const std::size_t tail = tail_.load(std::memory_order_acquire);
        return (head - tail) & kMask;
    }

    /// Check if empty. Approximate under concurrency.
    [[nodiscard]] bool empty() const noexcept {
        return head_.load(std::memory_order_acquire) ==
               tail_.load(std::memory_order_acquire);
    }

    /// Check if full. Approximate under concurrency.
    [[nodiscard]] bool full() const noexcept {
        const std::size_t head = head_.load(std::memory_order_acquire);
        const std::size_t tail = tail_.load(std::memory_order_acquire);
        return ((head + 1) & kMask) == tail;
    }

    /// Maximum number of elements the ring can hold (Capacity - 1 usable slots).
    [[nodiscard]] static constexpr std::size_t capacity() noexcept {
        return Capacity - 1;
    }

 private:
    static constexpr std::size_t kMask = Capacity - 1;

    // --- Producer side (own cache line) ---
    alignas(64) std::atomic<std::size_t> head_;

    // --- Consumer side (own cache line) ---
    alignas(64) std::atomic<std::size_t> tail_;

    // --- Data buffer ---
    alignas(64) T buffer_[Capacity];
};

}  // namespace kronos::ipc
