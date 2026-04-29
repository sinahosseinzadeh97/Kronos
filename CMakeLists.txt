cmake_minimum_required(VERSION 3.26)
project(Kronos
    VERSION 0.1.0
    LANGUAGES CXX
    DESCRIPTION "Full-stack quantitative research and trading system"
)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)
set(CMAKE_EXPORT_COMPILE_COMMANDS ON)

# --- Build options -----------------------------------------------------------
option(KRONOS_BUILD_TESTS      "Build unit tests"           ON)
option(KRONOS_BUILD_BENCHMARKS "Build latency benchmarks"   OFF)

if(KRONOS_BUILD_TESTS)
    enable_testing()
endif()

# --- Compiler hardening (per-target, NOT global) ----------------------------
# Flags like -Werror, -fno-exceptions, -fno-rtti are applied ONLY to kronos_core
# targets (see core/CMakeLists.txt) to avoid breaking FetchContent dependencies.
# Only -march=native is set globally for consistent µarch targeting.
add_compile_options(-march=native)

# --- FlatBuffers (header-only via FetchContent) ------------------------------
include(FetchContent)
FetchContent_Declare(
    flatbuffers
    GIT_REPOSITORY https://github.com/google/flatbuffers.git
    GIT_TAG        v24.3.25
    GIT_SHALLOW    TRUE
)
set(FLATBUFFERS_BUILD_TESTS OFF CACHE BOOL "" FORCE)
set(FLATBUFFERS_BUILD_FLATC OFF CACHE BOOL "" FORCE)
FetchContent_MakeAvailable(flatbuffers)

# --- Subdirectories ----------------------------------------------------------
add_subdirectory(core)

message(STATUS "Kronos ${PROJECT_VERSION} — Phase 1 C++ Execution Kernel configured")
