"""Codec test helpers: a 400 Hz tone, RMS, and fake ``c2fx_dec``/``c2fx_enc`` tools written as Python scripts."""

from __future__ import annotations

import math
import os
import stat
import sys
from array import array
from pathlib import Path

import pytest

from m17bench.codec import C2fxCli, LibCodec2

FAKE_DEC = """\
import sys
data = open(sys.argv[1], "rb").read()
out = b"".join(bytes([data[i]]) * 320 for i in range(0, len(data), 8))
open(sys.argv[2], "wb").write(out)
"""
FAKE_ENC = """\
import sys
data = open(sys.argv[1], "rb").read()
open(sys.argv[2], "wb").write(b"".join(bytes([i // 320 % 256]) * 8 for i in range(0, len(data), 320)))
"""
FAIL = """\
import sys
sys.stderr.write("boom\\n")
sys.exit(3)
"""


def tone(seconds: float = 1.0, hz: float = 400.0, rate: int = 8000, amplitude: int = 8000) -> bytes:
    n = int(seconds * rate)
    return array("h", (int(amplitude * math.sin(2 * math.pi * hz * i / rate)) for i in range(n))).tobytes()


def rms(pcm: bytes) -> float:
    samples = array("h", pcm)
    return math.sqrt(sum(s * s for s in samples) / max(1, len(samples)))


def _script(path: Path, body: str) -> None:
    path.write_text(f"#!{sys.executable}\n{body}", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


def fake_cli_dir(tmp_path: Path) -> Path:
    """A build dir whose ``c2fx_dec`` turns each 8-byte frame into 320 copies of its first byte."""
    build = tmp_path / "fake-c2fx" / "build"
    build.mkdir(parents=True)
    _script(build / "c2fx_dec", FAKE_DEC)
    _script(build / "c2fx_enc", FAKE_ENC)
    return build


def failing_cli_dir(tmp_path: Path) -> Path:
    build = tmp_path / "failing-c2fx" / "build"
    build.mkdir(parents=True)
    _script(build / "c2fx_dec", FAIL)
    _script(build / "c2fx_enc", FAIL)
    return build


def real_cli() -> C2fxCli:
    """The c2fx CLI named by ``M17BENCH_C2FX_CLI``; skips the test when unset or missing."""
    build = os.environ.get("M17BENCH_C2FX_CLI")
    if not build:
        pytest.skip("M17BENCH_C2FX_CLI not set")
    cli = C2fxCli(Path(build))
    if cli.missing():
        pytest.skip(cli.missing())
    return cli


def libcodec2() -> LibCodec2:
    """The system libcodec2; skips the test when it is not installed."""
    lib = LibCodec2.load()
    if lib is None:
        pytest.skip("libcodec2 not installed")
    return lib
