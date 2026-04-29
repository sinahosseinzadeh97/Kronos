"""
no_iterrows.py — flake8 plugin that detects non-vectorized pandas iteration.

Errors:
  KR001: Use of iterrows(), itertuples(), or apply(axis=1) detected.
         These patterns cause O(n) Python-level iteration over DataFrame
         rows and are prohibited in Kronos research code.

Install:
  Register via entry_points in pyproject.toml or setup.cfg:
    [options.entry_points]
    flake8.extension =
        KR0 = research.linting.no_iterrows:NoIterRowsChecker
"""

from __future__ import annotations

import ast
from typing import Any, Generator


class NoIterRowsChecker:
    """AST-based flake8 checker for banned pandas iteration patterns.

    Detects:
      - ``.iterrows()``
      - ``.itertuples()``
      - ``.apply(`` with ``axis=1``

    Reports error code ``KR001``.
    """

    name = "kronos-no-iterrows"
    version = "0.1.0"

    # Banned method names (exact attribute match).
    _BANNED_METHODS = {"iterrows", "itertuples"}

    def __init__(self, tree: ast.AST, filename: str = ""):
        self._tree = tree
        self._filename = filename

    def run(self) -> Generator[tuple[int, int, str, type], None, None]:
        """Yield (line, col, message, type) tuples for each violation."""
        for node in ast.walk(self._tree):
            # Check for .iterrows() and .itertuples()
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                method_name = node.func.attr
                if method_name in self._BANNED_METHODS:
                    yield (
                        node.lineno,
                        node.col_offset,
                        f"KR001 '{method_name}()' is prohibited — "
                        f"use vectorized pandas operations instead",
                        type(self),
                    )

                # Check for .apply(axis=1) — row-wise apply.
                if method_name == "apply":
                    for kw in node.keywords:
                        if kw.arg == "axis" and _is_literal_one(kw.value):
                            yield (
                                node.lineno,
                                node.col_offset,
                                "KR001 'apply(axis=1)' is prohibited — "
                                "use vectorized pandas operations instead",
                                type(self),
                            )
                            break


def _is_literal_one(node: ast.AST) -> bool:
    """Check if an AST node represents the literal integer 1."""
    if isinstance(node, ast.Constant):
        return node.value == 1
    # Python 3.7 compat (ast.Num deprecated but still parseable).
    if isinstance(node, ast.Num):  # type: ignore[attr-defined]
        return node.n == 1  # type: ignore[attr-defined]
    return False
