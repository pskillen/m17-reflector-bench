"""Recordings on disk: one folder per stream under ``<data>/recordings/<YYYY>/<MM>/<id>/``.

A recording is written into ``<id>.partial/`` and renamed when complete, so a reader never sees half of one.
``packets.ndjson`` is the source of truth and is made read-only; everything else can be rebuilt from it.
See docs/reference/recording-format.md.
"""

from __future__ import annotations

import json
import os
import re
import shutil
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

from m17bench.protocol.packets import StreamPacket
from m17bench.store.paths import PathError, inside
from m17bench.streams.analysis import analyse, codec_frames
from m17bench.streams.assembler import Arrival, Received, Stream

PACKETS = "packets.ndjson"
PAYLOAD = "payload.c2"
REPORT = "report.json"
PREV_REPORT = "report.prev.json"
CARD = "recording.json"
PARTIAL = ".partial"

# Writes extra files in the recording dir; returns {"wav": {...}, "decoders": {...}} (merged into the report).
Derive = Callable[[Path, list[bytes | None]], dict]

GB = 1_000_000_000  # max_gb counts decimal gigabytes
_ID_RE = re.compile(r"(\d{4})(\d{2})\d{2}T\d{6}\.\d{3}Z-[A-Z]-[0-9a-f]{4}(?:-\d+)?")


@dataclass(frozen=True)
class Recording:
    id: str
    path: Path
    card: dict
    report: dict


def format_peer(peer: tuple[str, int]) -> str:
    host, port = peer[0], peer[1]
    return f"[{host}]:{port}" if ":" in host else f"{host}:{port}"


def parse_peer(text: str) -> tuple[str, int]:
    host, _, port = text.rpartition(":")
    return host.strip("[]"), int(port)


def _id_stamp(t_utc_ns: int) -> str:
    seconds, ns = divmod(t_utc_ns, 1_000_000_000)
    return datetime.fromtimestamp(seconds, tz=UTC).strftime("%Y%m%dT%H%M%S") + f".{ns // 1_000_000:03d}Z"


def _write_json(path: Path, data: dict) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def load_stream(recording_dir: Path) -> Stream:
    """Rebuild the ``Stream`` a recording was written from, using only ``packets.ndjson`` and the card's link."""
    recording_dir = Path(recording_dir)
    card_path = recording_dir / CARD
    card = _read_json(card_path) if card_path.exists() else {}
    report_path = recording_dir / REPORT
    ended_by = _read_json(report_path).get("ended_by") if report_path.exists() else None
    packets: list[Received] = []
    with (recording_dir / PACKETS).open(encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            row = json.loads(line)
            data = bytes.fromhex(row["hex"])
            arrival = Arrival(data, parse_peer(row["peer"]), int(row["t_ns"]), int(row["utc_ns"]))
            packets.append(Received(arrival, StreamPacket.parse(data)))
    if not packets:
        raise ValueError(f"{recording_dir} holds no packets")
    first = packets[0]
    return Stream(card.get("link", "unknown"), first.arrival.peer, first.packet.sid, packets, ended_by)


def _build_report(
    folder: Path,
    stream: Stream,
    rec_id: str,
    *,
    module: str | None,
    self_: bool,
    synthetic_timing: bool,
    extra: dict | None,
    derive: Derive | None,
    sent_by: str | None = None,
) -> dict:
    """Write ``payload.c2`` (and whatever ``derive`` writes) into ``folder``, then write and return the report."""
    frames = codec_frames(stream)
    (folder / PAYLOAD).write_bytes(b"".join(f for f in frames if f is not None))
    report = analyse(stream, module=module, synthetic_timing=synthetic_timing)
    report["self"] = self_
    report["sent_by"] = sent_by
    report = {"id": rec_id, **report}
    report["files"] = {"packets": PACKETS, "c2": PAYLOAD, "wav": {}}
    report["decoders"] = {}
    if extra:
        report.update(extra)
    if derive is not None:
        derived = derive(folder, frames) or {}
        report["files"]["wav"].update(derived.get("wav", {}))
        report["decoders"].update(derived.get("decoders", {}))
        report.update({k: v for k, v in derived.items() if k not in ("wav", "decoders")})
    _write_json(folder / REPORT, report)
    return report


class RecordingStore:
    """Recordings under ``<data_dir>/recordings``. Ids look like ``20261129T154532.086Z-T-ac2b``."""

    def __init__(self, data_dir: Path) -> None:
        self.data_dir = Path(data_dir)
        self.root = self.data_dir / "recordings"

    # -- write ------------------------------------------------------------------------------------------------------

    def write(
        self,
        stream: Stream,
        *,
        link: str,
        module: str | None,
        self_: bool = False,
        synthetic_timing: bool = False,
        imported_from: str | None = None,
        derive: Derive | None = None,
        extra: dict | None = None,
        sent_by: str | None = None,
    ) -> Recording:
        """Write one stream. ``extra`` keys are added to the report (the importer records its bad lines there).

        ``self_`` means the source is the operator callsign; ``sent_by`` is the send id when this bench sent it."""
        if not stream.packets:
            raise ValueError("a recording needs at least one packet")
        stream = replace(stream, link=link)
        stamp = _id_stamp(stream.first_arrival.t_utc_ns)
        month_dir = self.root / stamp[0:4] / stamp[4:6]
        month_dir.mkdir(parents=True, exist_ok=True)
        rec_id, partial = self._claim(month_dir, f"{stamp}-{module or 'X'}-{stream.sid & 0xFFFF:04x}")
        try:
            with (partial / PACKETS).open("w", encoding="utf-8") as fh:
                for r in stream.packets:
                    row = {
                        "t_ns": r.arrival.t_mono_ns,
                        "utc_ns": r.arrival.t_utc_ns,
                        "peer": format_peer(r.arrival.peer),
                        "len": len(r.arrival.datagram),
                        "hex": r.arrival.datagram.hex(),
                    }
                    fh.write(json.dumps(row) + "\n")
            (partial / PACKETS).chmod(0o444)

            report = _build_report(
                partial,
                stream,
                rec_id,
                module=module,
                self_=self_,
                synthetic_timing=synthetic_timing,
                extra=extra,
                derive=derive,
                sent_by=sent_by,
            )

            card = {
                "id": rec_id,
                "link": link,
                "module": module,
                "src": report["src"],
                "dst": report["dst"],
                "started_utc": report["started_utc"],
                "duration_s": report["duration_s"],
                "frames": report["frames"]["ok"],
                "whole": report["verdict"]["whole"],
                "self": self_,
                "sent_by": sent_by,
                "label": None,
                "notes": None,
                "tags": [],
                "imported_from": imported_from,
                "timing": "synthetic" if synthetic_timing else "measured",
            }
            _write_json(partial / CARD, card)
            final = month_dir / rec_id
            partial.rename(final)
        except BaseException:
            shutil.rmtree(partial, ignore_errors=True)
            raise
        return Recording(rec_id, final, card, report)

    def _claim(self, month_dir: Path, base: str) -> tuple[str, Path]:
        n = 1
        while True:
            rec_id = base if n == 1 else f"{base}-{n}"
            final, partial = month_dir / rec_id, month_dir / (rec_id + PARTIAL)
            if not final.exists():
                try:
                    partial.mkdir()
                    return rec_id, partial
                except FileExistsError:
                    pass
            n += 1

    # -- read -------------------------------------------------------------------------------------------------------

    def _dirs(self) -> list[Path]:
        if not self.root.is_dir():
            return []
        out = []
        for path in self.root.glob("*/*/*"):
            if path.is_dir() and not path.name.endswith(PARTIAL) and (path / CARD).exists():
                out.append(path)
        return out

    def list(self, *, since: str | None = None, src: str | None = None, issues: bool | None = None) -> list[dict]:
        """Cards, newest first. ``since`` is an ISO 8601 UTC prefix such as ``2026-11-29`` or ``2026-11-29T15:00``.

        ``issues=True`` keeps recordings that are not whole, ``False`` only whole ones.
        """
        cards = []
        for path in self._dirs():
            card = _read_json(path / CARD)
            if since is not None and (card.get("started_utc") or "") < since:
                continue
            if src is not None and (card.get("src") or "").upper() != src.strip().upper():
                continue
            if issues is not None and bool(card.get("whole")) == issues:
                continue
            cards.append(card)
        cards.sort(key=lambda c: (c.get("started_utc") or "", c["id"]), reverse=True)
        return cards

    def path_of(self, id: str) -> Path:
        """The folder of recording ``id``. ``KeyError`` when unknown."""
        match = _ID_RE.fullmatch(id or "")
        if match is None:
            raise KeyError(id)
        try:
            path = inside(self.root, Path(match.group(1)) / match.group(2) / id)
        except PathError:
            raise KeyError(id) from None
        if not (path / CARD).is_file():
            raise KeyError(id)
        return path

    def get(self, id: str) -> Recording:
        path = self.path_of(id)
        return Recording(id, path, _read_json(path / CARD), _read_json(path / REPORT))

    # -- change -----------------------------------------------------------------------------------------------------

    def label(
        self, id: str, *, label: str | None = None, notes: str | None = None, tags: list[str] | None = None
    ) -> dict:
        """Set any of the label, notes and tags (``None`` leaves a field as it is). Returns the new card."""
        path = self.path_of(id)
        card = _read_json(path / CARD)
        if label is not None:
            card["label"] = label or None
        if notes is not None:
            card["notes"] = notes or None
        if tags is not None:
            card["tags"] = list(tags)
        _write_json(path / CARD, card)
        return card

    def reanalyse(self, id: str, *, derive: Derive | None = None) -> Recording:
        """Rebuild a recording's report, payload and WAVs from ``packets.ndjson``. The previous report is kept as
        ``report.prev.json``; old ``audio.*.wav`` files are removed first. The card's derived fields are refreshed;
        its label, notes and tags are kept."""
        path = self.path_of(id)
        card = _read_json(path / CARD)
        old = _read_json(path / REPORT)
        stream = load_stream(path)
        shutil.copyfile(path / REPORT, path / PREV_REPORT)
        for wav in path.glob("audio.*.wav"):
            wav.unlink()
        extra = {k: old[k] for k in ("import",) if k in old}
        report = _build_report(
            path,
            stream,
            id,
            module=card.get("module"),
            self_=bool(card.get("self", old.get("self", False))),
            synthetic_timing=card.get("timing") == "synthetic",
            extra=extra,
            derive=derive,
            sent_by=card.get("sent_by", old.get("sent_by")),
        )
        card.update(
            src=report["src"],
            dst=report["dst"],
            started_utc=report["started_utc"],
            duration_s=report["duration_s"],
            frames=report["frames"]["ok"],
            whole=report["verdict"]["whole"],
        )
        _write_json(path / CARD, card)
        return Recording(id, path, card, report)

    def remove(self, id: str) -> None:
        shutil.rmtree(self.path_of(id))

    def size_bytes(self) -> int:
        """Every file under ``recordings/``, partial folders included."""
        if not self.root.is_dir():
            return 0
        return sum(p.lstat().st_size for p in self.root.rglob("*") if p.is_file() and not p.is_symlink())

    def prune(
        self,
        *,
        retention_days: float | None,
        max_gb: float | None,
        dry_run: bool = False,
        now: datetime | None = None,
    ) -> list[str]:
        """Delete recordings older than ``retention_days``, then the oldest until ``recordings/`` fits ``max_gb``.

        A recording with a label or a tag is never deleted. ``None`` turns a limit off. Returns the ids deleted
        (with ``dry_run``, the ids that would be), oldest first.
        """
        if retention_days is None and max_gb is None:
            return []
        candidates = [c for c in self.list() if not c.get("label") and not c.get("tags")]
        candidates.sort(key=lambda c: (c.get("started_utc") or "", c["id"]))  # oldest first
        doomed: list[str] = []
        if retention_days is not None:
            cutoff = (now or datetime.now(UTC)) - timedelta(days=retention_days)
            stamp = cutoff.isoformat(timespec="milliseconds").replace("+00:00", "Z")
            doomed = [c["id"] for c in candidates if (c.get("started_utc") or "") < stamp]
        if max_gb is not None:
            budget = int(max_gb * GB)
            total = self.size_bytes() - sum(self._folder_bytes(i) for i in doomed)
            for card in candidates:
                if total <= budget:
                    break
                if card["id"] in doomed:
                    continue
                doomed.append(card["id"])
                total -= self._folder_bytes(card["id"])
        if not dry_run:
            for rec_id in doomed:
                shutil.rmtree(self.path_of(rec_id), ignore_errors=True)
        return doomed

    def _folder_bytes(self, id: str) -> int:
        path = self.path_of(id)
        return sum(p.lstat().st_size for p in path.rglob("*") if p.is_file() and not p.is_symlink())
