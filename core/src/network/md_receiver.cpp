// md_receiver.cpp — UDP multicast market data receiver implementation.
//
// SO_BUSY_POLL and SO_RCVBUF configuration.
// Sequence gap detection → book_stale flag.

#include "network/md_receiver.hpp"

#include <arpa/inet.h>
#include <netinet/in.h>
#include <sys/socket.h>
#include <unistd.h>

#include <cerrno>
#include <cstring>

namespace kronos::network {

MdReceiver::MdReceiver(const ReceiverConfig& config) noexcept
    : config_{config},
      socket_fd_{-1},
      expected_seq_{0},
      book_stale_{false},
      gap_count_{0},
      packet_count_{0} {}

MdReceiver::~MdReceiver() noexcept {
    close();
}

bool MdReceiver::init() noexcept {
    // Create UDP socket.
    socket_fd_ = ::socket(AF_INET, SOCK_DGRAM, 0);
    if (socket_fd_ < 0) {
        return false;
    }

    // Allow address reuse.
    int reuse = 1;
    ::setsockopt(socket_fd_, SOL_SOCKET, SO_REUSEADDR, &reuse, sizeof(reuse));

#ifdef SO_REUSEPORT
    ::setsockopt(socket_fd_, SOL_SOCKET, SO_REUSEPORT, &reuse, sizeof(reuse));
#endif

    // Set receive buffer size (64 MB default).
    uint32_t buf_size = config_.recv_buf_size;
    if (buf_size == 0) {
        buf_size = kDefaultRecvBufSize;
    }
    int buf_int = static_cast<int>(buf_size);
    ::setsockopt(socket_fd_, SOL_SOCKET, SO_RCVBUF, &buf_int, sizeof(buf_int));

    // SO_BUSY_POLL — Linux only.
#ifdef __linux__
    uint32_t busy_poll = config_.busy_poll_us;
    if (busy_poll == 0) {
        busy_poll = kDefaultBusyPollUs;
    }
    int bp = static_cast<int>(busy_poll);
    ::setsockopt(socket_fd_, SOL_SOCKET, SO_BUSY_POLL, &bp, sizeof(bp));
#endif

    // Bind to the multicast port.
    struct sockaddr_in addr{};
    addr.sin_family = AF_INET;
    addr.sin_port = htons(config_.port);
    addr.sin_addr.s_addr = htonl(INADDR_ANY);

    if (::bind(socket_fd_, reinterpret_cast<struct sockaddr*>(&addr),
               sizeof(addr)) < 0) {
        ::close(socket_fd_);
        socket_fd_ = -1;
        return false;
    }

    // Join the multicast group.
    struct ip_mreq mreq{};
    ::inet_pton(AF_INET, config_.multicast_group, &mreq.imr_multiaddr);

    if (config_.interface_addr != nullptr &&
        config_.interface_addr[0] != '\0') {
        ::inet_pton(AF_INET, config_.interface_addr, &mreq.imr_interface);
    } else {
        mreq.imr_interface.s_addr = htonl(INADDR_ANY);
    }

    if (::setsockopt(socket_fd_, IPPROTO_IP, IP_ADD_MEMBERSHIP,
                     &mreq, sizeof(mreq)) < 0) {
        ::close(socket_fd_);
        socket_fd_ = -1;
        return false;
    }

    return true;
}

int MdReceiver::recv_one(void* arena_ptr) noexcept {
    if (socket_fd_ < 0) {
        return 0;
    }

    // Receive buffer large enough for a single market data packet.
    // FlatBuffer Tick messages are typically < 256 bytes.
    alignas(64) uint8_t buf[2048];

    ssize_t n = ::recv(socket_fd_, buf, sizeof(buf), 0);
    if (n <= 0) {
        return 0;
    }

    packet_count_.fetch_add(1, std::memory_order_relaxed);

    // Parse the sequence number from the FlatBuffer.
    // The Tick table has sequence_num as the last field.
    // For now, extract sequence from a fixed offset or use
    // FlatBuffer verifier in a non-hot-path wrapper.
    //
    // Simplified: treat first 8 bytes after FlatBuffer header
    // as the sequence number for gap detection.
    // In production, this would use the generated FlatBuffer accessor.
    if (n >= 16) {
        uint64_t seq = 0;
        std::memcpy(&seq, buf + 8, sizeof(seq));

        if (expected_seq_ != 0 && seq != expected_seq_) {
            // Sequence gap detected.
            book_stale_.store(true, std::memory_order_release);
            gap_count_.fetch_add(1, std::memory_order_relaxed);
        }
        expected_seq_ = seq + 1;
    }

    // Write raw packet into arena for downstream processing.
    if (arena_ptr != nullptr) {
        auto* dest = static_cast<uint8_t*>(arena_ptr);
        std::memcpy(dest, buf, static_cast<std::size_t>(n));
    }

    return static_cast<int>(n);
}

void MdReceiver::close() noexcept {
    if (socket_fd_ >= 0) {
        ::close(socket_fd_);
        socket_fd_ = -1;
    }
}

}  // namespace kronos::network
