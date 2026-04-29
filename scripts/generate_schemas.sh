#!/usr/bin/env bash
# generate_schemas.sh — Compile FlatBuffers IDL to C++ headers and Python modules.
#
# Side effects:
#   - Writes generated C++ headers to core/include/kronos/generated/
#   - Writes generated Python modules to research/generated/
#   - Overwrites any existing generated files in those directories.
#
# Prerequisites:
#   - flatc (FlatBuffers compiler) must be on PATH.
#
# Usage:
#   ./scripts/generate_schemas.sh

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SCHEMA_DIR="${REPO_ROOT}/schemas"
CPP_OUT="${REPO_ROOT}/core/include/kronos/generated"
PY_OUT="${REPO_ROOT}/research/generated"

echo "Kronos Schema Generator"
echo "========================"
echo "Schema dir: ${SCHEMA_DIR}"
echo ""

# Verify flatc is available
if ! command -v flatc &> /dev/null; then
    echo "ERROR: flatc not found on PATH. Install FlatBuffers compiler."
    exit 1
fi
echo "Using $(flatc --version)"

# Create output directories
mkdir -p "${CPP_OUT}"
mkdir -p "${PY_OUT}"

# Generate C++ headers
echo ""
echo "Generating C++ headers → ${CPP_OUT}"
flatc --cpp --gen-mutable --gen-object-api --scoped-enums \
    -o "${CPP_OUT}" \
    "${SCHEMA_DIR}"/*.fbs
echo "  Done."

# Generate Python modules
echo ""
echo "Generating Python modules → ${PY_OUT}"
flatc --python \
    -o "${PY_OUT}" \
    "${SCHEMA_DIR}"/*.fbs
echo "  Done."

# Summary
echo ""
echo "Generated files:"
echo "  C++:    $(find "${CPP_OUT}" -name '*_generated.h' | wc -l | tr -d ' ') headers"
echo "  Python: $(find "${PY_OUT}" -name '*.py' | wc -l | tr -d ' ') modules"
echo ""
echo "Schema generation complete."
