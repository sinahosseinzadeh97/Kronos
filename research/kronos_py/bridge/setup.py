"""
setup.py — Build the Cython bridge extension against core/include/.

Usage:
    cd research/kronos_py/bridge
    python setup.py build_ext --inplace

Compiler flags: -O3 -march=native -std=c++20
Links directly against core/src/orderbook/book.cpp (no CMake dependency).
"""

import os
import numpy as np
from setuptools import setup, Extension
from Cython.Build import cythonize

# Paths relative to this setup.py file.
BRIDGE_DIR = os.path.dirname(os.path.abspath(__file__))
CORE_INCLUDE = os.path.normpath(os.path.join(BRIDGE_DIR, "..", "..", "..", "core", "include"))
CORE_SRC = os.path.normpath(os.path.join(BRIDGE_DIR, "..", "..", "..", "core", "src"))

# Source files: our .pyx plus the C++ OrderBook implementation.
sources = [
    os.path.join(BRIDGE_DIR, "_cython_bridge.pyx"),
    os.path.join(CORE_SRC, "orderbook", "book.cpp"),
]

extensions = [
    Extension(
        name="_cython_bridge",
        sources=sources,
        include_dirs=[
            CORE_INCLUDE,
            np.get_include(),
        ],
        language="c++",
        extra_compile_args=[
            "-O3",
            "-march=native",
            "-std=c++20",
            "-Wno-unreachable-code",  # Cython generates some; silence it.
        ],
        extra_link_args=[
            "-std=c++20",
        ],
    ),
]

setup(
    name="kronos_cython_bridge",
    version="0.1.0",
    description="Cython bridge to the Kronos C++ execution kernel",
    ext_modules=cythonize(
        extensions,
        compiler_directives={
            "language_level": "3",
            "boundscheck": False,
            "wraparound": False,
            "cdivision": True,
        },
    ),
)
