# core/CMakeLists.txt — Kronos C++ Execution Kernel
#
# Targets:
#   kronos_core       — static library (memory, orderbook, network, IPC)
#   kronos_tests      — Catch2 unit test executable
#   kronos_benchmarks — latency benchmark executable (guarded by option)

# =============================================================================
# Dependencies via FetchContent
# =============================================================================
include(FetchContent)

# --- Catch2 (test framework) ---
if(KRONOS_BUILD_TESTS)
    FetchContent_Declare(
        Catch2
        GIT_REPOSITORY https://github.com/catchorg/Catch2.git
        GIT_TAG        v3.5.2
        GIT_SHALLOW    TRUE
    )
    FetchContent_MakeAvailable(Catch2)
    list(APPEND CMAKE_MODULE_PATH ${catch2_SOURCE_DIR}/extras)
endif()

# =============================================================================
# kronos_core — Static Library
# =============================================================================

# Collect source files. Scanner requires AVX2 — conditionally compiled.
set(KRONOS_CORE_SOURCES
    src/orderbook/book.cpp
    src/network/md_receiver.cpp
    src/oms/order_manager.cpp
    src/oms/pre_trade_risk.cpp
    src/sor/smart_order_router.cpp
)

# Only compile scanner on x86_64 with AVX2 support.
include(CheckCXXCompilerFlag)
check_cxx_compiler_flag("-mavx2" COMPILER_SUPPORTS_AVX2)
if(COMPILER_SUPPORTS_AVX2)
    list(APPEND KRONOS_CORE_SOURCES src/signals/scanner.cpp)
endif()

add_library(kronos_core STATIC ${KRONOS_CORE_SOURCES})

target_include_directories(kronos_core
    PUBLIC
        ${CMAKE_CURRENT_SOURCE_DIR}/include
)

target_compile_features(kronos_core PUBLIC cxx_std_20)

target_compile_options(kronos_core PRIVATE
    -O3
    -Wall
    -Wextra
    -Wpedantic
    -Werror
    -fno-rtti                # hot-path: no RTTI overhead
)

# Link platform-specific libraries.
if(CMAKE_SYSTEM_NAME STREQUAL "Linux")
    target_link_libraries(kronos_core PRIVATE rt)  # For shm_open on Linux.
endif()

find_package(Threads REQUIRED)
target_link_libraries(kronos_core PRIVATE Threads::Threads)

# =============================================================================
# kronos_tests — Catch2 Unit Tests
# =============================================================================
if(KRONOS_BUILD_TESTS)
    add_executable(kronos_tests
        tests/test_orderbook.cpp
        tests/test_arena.cpp
        tests/test_spsc_ring.cpp
        tests/test_queue_position.cpp
        tests/test_order_manager.cpp
        tests/test_pre_trade_risk.cpp
        tests/test_smart_order_router.cpp
    )

    target_link_libraries(kronos_tests
        PRIVATE
            kronos_core
            Catch2::Catch2WithMain
    )

    target_compile_options(kronos_tests PRIVATE
        -O2
        -Wall
        -Wextra
    )

    include(CTest)
    include(Catch)
    catch_discover_tests(kronos_tests)
endif()

# =============================================================================
# kronos_benchmarks — Latency Benchmarks
# =============================================================================
if(KRONOS_BUILD_BENCHMARKS)
    # Orderbook benchmark (no AVX2 dependency).
    add_executable(bench_orderbook benchmarks/bench_orderbook.cpp)
    target_link_libraries(bench_orderbook PRIVATE kronos_core)
    target_compile_options(bench_orderbook PRIVATE -O3)

    # Arena benchmark (no AVX2 dependency).
    add_executable(bench_arena benchmarks/bench_arena.cpp)
    target_link_libraries(bench_arena PRIVATE kronos_core)
    target_compile_options(bench_arena PRIVATE -O3)

    # Scanner benchmark (AVX2 required).
    if(COMPILER_SUPPORTS_AVX2)
        add_executable(bench_scanner benchmarks/bench_scanner.cpp)
        target_link_libraries(bench_scanner PRIVATE kronos_core)
        target_compile_options(bench_scanner PRIVATE -O3 -mavx2)
    endif()
endif()
