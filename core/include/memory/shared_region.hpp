// shared_region.hpp — POSIX mmap shared memory region for cross-process IPC.
//
// 512 MB default region. Mappable by both C++ kernel and Python processes.
// Header contains magic number, version, and write sequence counter for
// consistency detection.

#pragma once

#include <fcntl.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>

#include <atomic>
#include <cstddef>
#include <cstdint>
#include <cstdlib>
#include <cstring>
#include <type_traits>

namespace kronos::memory {

/// Header at the start of every shared memory region.
/// Must be standard-layout so both C++ and Python (via ctypes/struct) can read it.
struct SharedRegionHeader {
    uint64_t magic;                          // 0x4B524F4E4F533031 ("KRONOS01")
    uint32_t version;                        // Region format version
    uint32_t _padding;                       // Alignment padding
    alignas(64) std::atomic<uint64_t> write_seq;  // Write sequence counter
};

static_assert(std::is_standard_layout_v<SharedRegionHeader>,
              "SharedRegionHeader must be standard-layout for cross-process IPC");

/// Magic number: ASCII "KRONOS01" = 0x4B524F4E4F533031
inline constexpr uint64_t kSharedRegionMagic = 0x4B524F4E4F533031ULL;

/// Current region format version.
inline constexpr uint32_t kSharedRegionVersion = 1;

/// Default shared region size: 512 MB.
inline constexpr std::size_t kDefaultSharedRegionSize = 512ULL * 1024 * 1024;

/// RAII wrapper around a POSIX shared memory region.
///
/// Usage:
///   auto region = SharedRegion::create("/kronos-md", size);
///   auto region = SharedRegion::open("/kronos-md", size);
///
/// The region is munmap'd on destruction. Call SharedRegion::unlink() to
/// remove the shm segment from the filesystem.
class SharedRegion {
 public:
    ~SharedRegion() noexcept {
        if (base_ != nullptr && base_ != MAP_FAILED) {
            ::munmap(base_, total_size_);
        }
        if (fd_ >= 0) {
            ::close(fd_);
        }
    }

    // Non-copyable.
    SharedRegion(const SharedRegion&) = delete;
    SharedRegion& operator=(const SharedRegion&) = delete;

    // Movable.
    SharedRegion(SharedRegion&& other) noexcept
        : base_{other.base_},
          total_size_{other.total_size_},
          fd_{other.fd_} {
        other.base_ = nullptr;
        other.total_size_ = 0;
        other.fd_ = -1;
    }

    SharedRegion& operator=(SharedRegion&& other) noexcept {
        if (this != &other) {
            if (base_ != nullptr && base_ != MAP_FAILED) {
                ::munmap(base_, total_size_);
            }
            if (fd_ >= 0) {
                ::close(fd_);
            }
            base_ = other.base_;
            total_size_ = other.total_size_;
            fd_ = other.fd_;
            other.base_ = nullptr;
            other.total_size_ = 0;
            other.fd_ = -1;
        }
        return *this;
    }

    /// Create a new shared memory region. Initializes the header.
    /// Calls std::terminate() on failure.
    [[nodiscard]] static SharedRegion create(
        const char* name,
        std::size_t data_size = kDefaultSharedRegionSize) noexcept {
        const std::size_t total = sizeof(SharedRegionHeader) + data_size;

        // 0660: owner+group read/write only.
        // The shared memory region contains live trading positions
        // and open order state. World-readable (0666) would expose
        // this to any process on the machine — unacceptable.
        // Both the C++ kernel and Python process must run under
        // the same Unix group (kronos_trading) for IPC to work.
        int fd = ::shm_open(name, O_CREAT | O_RDWR | O_TRUNC, 0660);
        if (fd < 0) [[unlikely]] {
            std::terminate();
        }

        if (::ftruncate(fd, static_cast<off_t>(total)) != 0) [[unlikely]] {
            ::close(fd);
            std::terminate();
        }

        void* base = ::mmap(nullptr, total, PROT_READ | PROT_WRITE,
                            MAP_SHARED, fd, 0);
        if (base == MAP_FAILED) [[unlikely]] {
            ::close(fd);
            std::terminate();
        }

        // Initialize the header.
        auto* header = static_cast<SharedRegionHeader*>(base);
        header->magic = kSharedRegionMagic;
        header->version = kSharedRegionVersion;
        header->_padding = 0;
        header->write_seq.store(0, std::memory_order_release);

        return SharedRegion{base, total, fd};
    }

    /// Open an existing shared memory region. Validates the header.
    /// Calls std::terminate() on failure or magic mismatch.
    [[nodiscard]] static SharedRegion open(
        const char* name,
        std::size_t data_size = kDefaultSharedRegionSize) noexcept {
        const std::size_t total = sizeof(SharedRegionHeader) + data_size;

        // 0660: owner+group read/write only.
        // The shared memory region contains live trading positions
        // and open order state. World-readable (0666) would expose
        // this to any process on the machine — unacceptable.
        // Both the C++ kernel and Python process must run under
        // the same Unix group (kronos_trading) for IPC to work.
        int fd = ::shm_open(name, O_RDWR, 0660);
        if (fd < 0) [[unlikely]] {
            std::terminate();
        }

        void* base = ::mmap(nullptr, total, PROT_READ | PROT_WRITE,
                            MAP_SHARED, fd, 0);
        if (base == MAP_FAILED) [[unlikely]] {
            ::close(fd);
            std::terminate();
        }

        // Validate header.
        auto* header = static_cast<SharedRegionHeader*>(base);
        if (header->magic != kSharedRegionMagic) [[unlikely]] {
            ::munmap(base, total);
            ::close(fd);
            std::terminate();
        }

        return SharedRegion{base, total, fd};
    }

    /// Remove the shared memory segment from the filesystem.
    static void unlink(const char* name) noexcept {
        ::shm_unlink(name);
    }

    /// Pointer to the header.
    [[nodiscard]] SharedRegionHeader* header() noexcept {
        return static_cast<SharedRegionHeader*>(base_);
    }

    [[nodiscard]] const SharedRegionHeader* header() const noexcept {
        return static_cast<const SharedRegionHeader*>(base_);
    }

    /// Pointer to the usable data region (past the header).
    [[nodiscard]] void* data() noexcept {
        return static_cast<uint8_t*>(base_) + sizeof(SharedRegionHeader);
    }

    [[nodiscard]] const void* data() const noexcept {
        return static_cast<const uint8_t*>(base_) + sizeof(SharedRegionHeader);
    }

    /// Size of the usable data region (excluding header).
    [[nodiscard]] std::size_t data_size() const noexcept {
        return total_size_ - sizeof(SharedRegionHeader);
    }

    /// Total mapped size (header + data).
    [[nodiscard]] std::size_t total_size() const noexcept {
        return total_size_;
    }

    /// Increment write sequence counter. Used by producers to signal new data.
    void advance_write_seq() noexcept {
        header()->write_seq.fetch_add(1, std::memory_order_release);
    }

    /// Read current write sequence counter.
    [[nodiscard]] uint64_t write_seq() const noexcept {
        return header()->write_seq.load(std::memory_order_acquire);
    }

 private:
    SharedRegion(void* base, std::size_t total_size, int fd) noexcept
        : base_{base}, total_size_{total_size}, fd_{fd} {}

    void* base_;
    std::size_t total_size_;
    int fd_;
};

}  // namespace kronos::memory
