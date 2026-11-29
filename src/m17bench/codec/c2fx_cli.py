"""The c2fx host command-line tools (``c2fx_enc``, ``c2fx_dec``; MIT, https://github.com/pskillen/c2fx).

``c2fx_dec`` has no lost-frame input, so present frames are decoded in one run (decoder state carries across them)
and silence is spliced in where each lost frame was.
"""

from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path

from m17bench.codec.base import FRAME_BYTES, PCM_FRAME_BYTES, CodecError, check_frames, pad_pcm

TIMEOUT_S = 30
VERSION_TIMEOUT_S = 2
ENC = "c2fx_enc"
DEC = "c2fx_dec"


def _version(build_dir: Path) -> str:
    try:
        done = subprocess.run(
            ["git", "-C", str(build_dir.parent), "describe", "--tags", "--exact-match"],
            capture_output=True,
            text=True,
            timeout=VERSION_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return "cli"
    tag = done.stdout.strip()
    return tag if done.returncode == 0 and tag else "cli"


class C2fxCli:
    """Decoder and Encoder backed by ``<build_dir>/c2fx_dec`` and ``<build_dir>/c2fx_enc``."""

    name = "c2fx"

    def __init__(self, build_dir: Path) -> None:
        self.build_dir = Path(build_dir).expanduser()
        self.enc = self.build_dir / ENC
        self.dec = self.build_dir / DEC
        self._version: str | None = None

    @property
    def version(self) -> str:
        if self._version is None:
            self._version = _version(self.build_dir)
        return self._version

    def missing(self) -> str | None:
        """Why this backend cannot run, or ``None`` when both tools are there."""
        for tool in (self.dec, self.enc):
            if not tool.is_file():
                return f"{tool} not found"
        return None

    def _run(self, tool: Path, src: Path, dst: Path) -> bytes:
        try:
            done = subprocess.run([str(tool), str(src), str(dst)], capture_output=True, timeout=TIMEOUT_S, check=False)
        except subprocess.TimeoutExpired:
            raise CodecError(f"{tool.name} took longer than {TIMEOUT_S} s") from None
        except OSError as exc:
            raise CodecError(f"{tool.name}: {exc}") from None
        if done.returncode != 0:
            stderr = done.stderr.decode("utf-8", "replace").strip()
            raise CodecError(f"{tool.name} exited {done.returncode}: {stderr}")
        return dst.read_bytes() if dst.exists() else b""

    def decode_frames(self, frames: list[bytes | None]) -> bytes:
        check_frames(frames)
        present = [f for f in frames if f is not None]
        if not present:
            return bytes(PCM_FRAME_BYTES * len(frames))
        with tempfile.TemporaryDirectory(prefix="m17bench-c2fx-") as tmp:
            src, dst = Path(tmp) / "in.c2", Path(tmp) / "out.pcm"
            src.write_bytes(b"".join(present))
            pcm = self._run(self.dec, src, dst)
        if len(pcm) != len(present) * PCM_FRAME_BYTES:
            raise CodecError(f"{DEC} gave {len(pcm)} bytes for {len(present)} frames")
        out = bytearray()
        at = 0
        for frame in frames:
            if frame is None:
                out += bytes(PCM_FRAME_BYTES)
            else:
                out += pcm[at : at + PCM_FRAME_BYTES]
                at += PCM_FRAME_BYTES
        return bytes(out)

    def encode_pcm(self, pcm: bytes) -> list[bytes]:
        pcm = pad_pcm(pcm)
        if not pcm:
            return []
        with tempfile.TemporaryDirectory(prefix="m17bench-c2fx-") as tmp:
            src, dst = Path(tmp) / "in.pcm", Path(tmp) / "out.c2"
            src.write_bytes(pcm)
            bits = self._run(self.enc, src, dst)
        n = len(pcm) // PCM_FRAME_BYTES
        if len(bits) != n * FRAME_BYTES:
            raise CodecError(f"{ENC} gave {len(bits)} bytes for {n} frames")
        return [bits[i : i + FRAME_BYTES] for i in range(0, len(bits), FRAME_BYTES)]
