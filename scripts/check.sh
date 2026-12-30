#!/usr/bin/env bash
# One-command quality gate: lint, format, types, architecture, dead code, licences, tests, build.
# Usage: scripts/check.sh [extra pytest args], e.g. scripts/check.sh -m "not browser"
set -euo pipefail
cd "$(dirname "$0")/.."
export ORT_DISABLE_TELEMETRY=1 PYTHONHASHSEED=0
run() { printf '\n==> %s\n' "$*"; "$@"; }
run uv run --frozen ruff check .
run uv run --frozen ruff format --check .
run uv run --frozen mypy
run uv run --frozen lint-imports
run uv run --frozen python scripts/dead_code.py
run uv run --frozen python scripts/license_check.py
run uv run --frozen pytest -q "$@"
run uv build --quiet --out-dir dist
printf '\nall gates passed\n'
