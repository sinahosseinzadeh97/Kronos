// md_receiver.hpp — UDP multicast market data receiver.
//
// SO_BUSY_POLL = 50µs (Linux only). SO_RCVBUF = 64MB.
// Sequence gap detection → book_stale flag.
// Writes parsed Tick directly into Warm Arena.

#pragma once

#include <atomic>
#include <cstddef>
#include <cstdint>



namespace kronos::network {

/// Parsed tick data matching market_data.fbs Tick fields.
/// Standard-layout for IPC. No float/double.
struct ParsedTick {
    uint64_t timestamp_ns;
    uint64_t receive_ns;
    int64_t  bid_price;
    int64_t  ask_price;
    int64_t  bid_size;
    int64_t  ask_size;
    int64_t  last_price;
    int64_t  last_size;
    uint64_t sequence_num;
    uint32_t instrument_id;
    uint32_t _padding;
};

static_assert(std::is_standard_layout_v<ParsedTick>,
              "ParsedTick must be standard-layout");

/// Configuration for the multicast receiver.
struct ReceiverConfig {
    const char* multicast_group;   // e.g., "239.1.1.1"
    const char* interface_addr;    // e.g., "0.0.0.0"
    uint16_t    port;              // e.g., 5000
    uint32_t    recv_buf_size;     // SO_RCVBUF, default 64MB
    uint32_t    busy_poll_us;      // SO_BUSY_POLL, default 50 (Linux)
};

/// UDP multicast market data receiver.
///
/// Receives raw packets, parses FlatBuffer Tick messages, detects
/// sequence gaps, and writes parsed ticks into a warm arena.
class MdReceiver {
 public:
    explicit MdReceiver(const ReceiverConfig& config) noexcept;
    ~MdReceiver() noexcept;

    MdReceiver(const MdReceiver&) = delete;
    MdReceiver& operator=(const MdReceiver&) = delete;

    /// Initialize the socket. Returns true on success.
    bool init() noexcept;

    /// Receive one packet. Returns number of bytes received, 0 on error.
    /// Parses the FlatBuffer, checks sequence, writes to arena.
    int recv_one(void* arena_ptr) noexcept;

    /// Whether the book is stale due to sequence gaps.
    [[nodiscard]] bool is_stale() const noexcept {
        return book_stale_.load(std::memory_order_acquire);
    }

    /// Clear the stale flag (after recovery).
    void clear_stale() noexcept {
        book_stale_.store(false, std::memory_order_release);
    }

    /// Number of sequence gaps detected.
    [[nodiscard]] uint64_t gap_count() const noexcept {
        return gap_count_.load(std::memory_order_relaxed);
    }

    /// Total packets received.
    [[nodiscard]] uint64_t packet_count() const noexcept {
        return packet_count_.load(std::memory_order_relaxed);
    }

    /// Close the socket.
    void close() noexcept;

 private:
    ReceiverConfig config_;
    int socket_fd_;
    uint64_t expected_seq_;
    std::atomic<bool> book_stale_;
    std::atomic<uint64_t> gap_count_;
    std::atomic<uint64_t> packet_count_;
};

inline constexpr uint32_t kDefaultRecvBufSize = 64 * 1024 * 1024;  // 64 MB
inline constexpr uint32_t kDefaultBusyPollUs = 50;                  // 50 µs

}  // namespace kronos::network
