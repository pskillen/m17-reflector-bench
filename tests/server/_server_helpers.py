"""Helpers for daemon and API tests: a 78-frame stream, waiting, and a config pointing at a fake reflector."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from streams._streams_helpers import packet

NO_CODECS = {"c2fx_cli": None, "libcodec2": "off"}


def datagrams(sid: int, **kw) -> list[bytes]:
    """78 frames (the last with the end bit) and a 0x8000 trailer."""
    frames = [packet(i if i < 77 else i | 0x8000, sid=sid, **kw) for i in range(78)]
    return [p.to_bytes() for p in frames] + [packet(0x8000, sid=sid, **kw).to_bytes()]


async def wait_until(predicate, timeout: float = 5.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError("condition not met in time")
        await asyncio.sleep(0.02)


def write_config(path: Path, data: Path, host: str, port: int, **link) -> Path:
    raw = {
        "operator_callsign": "N0CALL",
        "data_dir": str(data),
        "codec": NO_CODECS,
        "links": [{"id": "m17-tst", "host": host, "port": port, "module": "T", **link}],
    }
    path.write_text(json.dumps(raw), encoding="utf-8")
    return path
