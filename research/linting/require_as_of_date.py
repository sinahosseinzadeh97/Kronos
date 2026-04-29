"""
require_as_of_date.py — flake8 plugin enforcing as_of_date in data queries.

Errors:
  KR002: Call to tick_loader or universe_builder function without
         explicit ``as_of_date`` keyword argument.

All data queries in Kronos MUST specify an observation point to prevent
lookahead bias and ensure point-in-time correctness.

Install:
  Register via entry_points in pyproject.toml or setup.cfg:
    [options.entry_points]
    flake8.extension =
        KR0 = research.linting.require_as_of_date:RequireAsOfDateChecker
"""

from __future__ import annotations

import ast
from typing import Generator


# Module names whose function calls require as_of_date.
_MONITORED_MODULES = {"tick_loader", "universe_builder"}


class RequireAsOfDateChecker:
    """AST-based flake8 checker for missing as_of_date keyword argument.

    Detects calls like:
      - ``tick_loader.load_ticks(...)`` without ``as_of_date=...``
      - ``universe_builder.build_universe(...)`` without ``as_of_date=...``

    Reports error code ``KR002``.
    """

    name = "kronos-require-as-of-date"
    version = "0.1.0"

    def __init__(self, tree: ast.AST, filename: str = ""):
        self._tree = tree
        self._filename = filename

    def run(self) -> Generator[tuple[int, int, str, type], None, None]:
        """Yield (line, col, message, type) tuples for each violation."""
        for node in ast.walk(self._tree):
            if not isinstance(node, ast.Call):
                continue

            module_name = _get_module_name(node.func)
            if module_name not in _MONITORED_MODULES:
                continue

            # Check if as_of_date is present as a keyword argument.
            has_as_of_date = any(
                kw.arg == "as_of_date" for kw in node.keywords
            )

            if not has_as_of_date:
                func_name = _get_full_name(node.func)
                yield (
                    node.lineno,
                    node.col_offset,
                    f"KR002 '{func_name}' called without explicit "
                    f"'as_of_date' keyword argument — required for "
                    f"temporal correctness",
                    type(self),
                )


def _get_module_name(node: ast.AST) -> str:
    """Extract the module/object name from a call's function node.

    For ``tick_loader.load_ticks()``, returns ``"tick_loader"``.
    For ``foo.bar.load_ticks()``, returns ``"bar"`` (immediate parent).
    """
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
        return node.value.id
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Attribute):
        return node.value.attr
    return ""


def _get_full_name(node: ast.AST) -> str:
    """Get a human-readable dotted name from an AST function node."""
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
        return f"{node.value.id}.{node.attr}"
    if isinstance(node, ast.Attribute):
        return f"...{node.attr}"
    if isinstance(node, ast.Name):
        return node.id
    return "<unknown>"
