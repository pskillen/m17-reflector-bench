#!/usr/bin/env bash
# The local gate: lint, format check, tests (browser tests excluded).
set -euo pipefail
cd "$(dirname "$0")/.."
.venv/bin/ruff check .
.venv/bin/ruff format --check .
.venv/bin/pytest -q -m "not e2e"
