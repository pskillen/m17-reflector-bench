#!/usr/bin/env bash
# The browser tests (Playwright, Chromium): `uv sync --extra dev --extra e2e` first, and Playwright's Chromium
# (`.venv/bin/playwright install chromium`), or M17BENCH_E2E_CHANNEL=chrome for an installed Google Chrome.
# Screenshots and traces of failures go to test-results/. Extra arguments go to pytest.
set -euo pipefail
cd "$(dirname "$0")/.."
if ! .venv/bin/python -c "import playwright" 2>/dev/null; then
  echo "e2e: Playwright is not installed: run uv sync --extra dev --extra e2e" >&2
  exit 1
fi
.venv/bin/pytest -q -m e2e tests/e2e "$@"
