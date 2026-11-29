"""Import the older ``.m17s`` capture files into the store.

An ``.m17s`` file is text, one 54-byte stream packet per line as hex, named
``<UTC YYYYMMDDTHHMMSS.ffffffZ>-<sid>.m17s``. A sibling ``.json`` summary may say whether the stream was our own
(``self``); nothing else is read from it. The files carry no arrival times, so packets are spaced 40 ms apart from
the start time in the name and the recording is marked ``synthetic`` timing.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path

from m17bench.protocol.packets import StreamPacket, classify
from m17bench.store.recordings import Derive, Recording, RecordingStore
from m17bench.streams.assembler import Arrival, Received, Stream

SPACING_NS = 40_000_000
IMPORT_PEER = ("0.0.0.0", 0)
_NAME_RE = re.compile(r"(\d{8}T\d{6})\.(\d{1,9})Z-([0-9a-fA-F]{1,4})")


class M17sImportError(ValueError):
    """A file that cannot be imported at all (bad name, no valid packets)."""


def _start_ns(path: Path) -> int:
    match = _NAME_RE.match(path.stem)
    if match is None:
        raise M17sImportError(f"{path.name}: expected a name like 20261129T154532.086793Z-ac2b.m17s")
    stamp = datetime.strptime(match.group(1), "%Y%m%dT%H%M%S").replace(tzinfo=UTC)
    fraction = match.group(2).ljust(9, "0")
    return int(stamp.timestamp()) * 1_000_000_000 + int(fraction)


def _self_flag(path: Path) -> bool:
    summary = path.with_suffix(".json")
    if not summary.is_file():
        return False
    try:
        return bool(json.loads(summary.read_text(encoding="utf-8")).get("self", False))
    except (OSError, ValueError, AttributeError):
        return False


def read_m17s(path: Path, *, link: str = "import") -> tuple[Stream, int]:
    """The stream in one ``.m17s`` file and its count of bad lines, without storing it."""
    path = Path(path)
    start_ns = _start_ns(path)
    packets: list[Received] = []
    bad = 0
    for line in path.read_text(encoding="ascii", errors="replace").splitlines():
        text = line.strip()
        if not text:
            continue
        try:
            data = bytes.fromhex(text)
        except ValueError:
            bad += 1
            continue
        packet = classify(data)
        if not isinstance(packet, StreamPacket):
            bad += 1
            continue
        t = start_ns + len(packets) * SPACING_NS
        packets.append(Received(Arrival(data, IMPORT_PEER, t, t), packet))
    if not packets:
        raise M17sImportError(f"{path.name}: no valid stream packets ({bad} bad lines)")
    ended_by = "end_bit" if any(r.packet.last for r in packets) else "stopped"
    return Stream(link, IMPORT_PEER, packets[0].packet.sid, packets, ended_by), bad


def _import_file(
    path: Path, store: RecordingStore, *, module: str | None, link: str, derive: Derive | None
) -> Recording:
    stream, bad = read_m17s(path, link=link)
    return store.write(
        stream,
        link=link,
        module=module,
        self_=_self_flag(path),
        synthetic_timing=True,
        imported_from=path.name,
        derive=derive,
        extra={"import": {"file": path.name, "bad_lines": bad}},
    )


def import_m17s(
    path: Path, store: RecordingStore, *, module: str | None = None, link: str = "import", derive: Derive | None = None
) -> list[Recording]:
    """Import one ``.m17s`` file, or every ``.m17s`` in a directory (sorted by name). Bad lines are counted in the
    report's ``import.bad_lines``, not fatal."""
    path = Path(path)
    files = sorted(path.glob("*.m17s")) if path.is_dir() else [path]
    return [_import_file(f, store, module=module, link=link, derive=derive) for f in files]
