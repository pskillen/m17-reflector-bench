"""Each package imports on its own in a fresh interpreter (catches import cycles hidden by test import order)."""

from __future__ import annotations

import subprocess
import sys

import pytest

MODULES = ["m17bench.cli", "m17bench.config", "m17bench.store", "m17bench.codec", "m17bench.server", "m17bench.tx"]


@pytest.mark.parametrize("module", MODULES)
def test_imports_alone(module: str) -> None:
    cmd = [sys.executable, "-c", f"import {module}"]
    done = subprocess.run(cmd, capture_output=True, text=True, timeout=60, check=False)
    assert done.returncode == 0, done.stderr


def test_cli_start_does_not_load_scipy() -> None:
    code = "import sys, m17bench.cli; sys.exit('scipy' in sys.modules or 'numpy' in sys.modules)"
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60, check=False)
    assert done.returncode == 0, done.stderr or "scipy or numpy loaded at CLI start"
