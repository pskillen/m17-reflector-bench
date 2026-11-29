"""Clips: what the bench can send. A clip is a list of 16-byte M17 voice payloads (two 8-byte Codec 2 3200 frames
each, earlier first), stored once by content under ``<data>/clips/<sha256>/{clip.json, payloads.bin}``.

Clips come from WAV files (through an encoder), ``.c2`` files, payload files (``.bin``), recordings and the
built-ins shipped in ``builtin_clips/``. Nothing here transmits. See docs/features/clips/README.md.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import cache
from importlib import resources
from pathlib import Path

from m17bench.codec.base import FRAME_BYTES, FRAME_SAMPLES, CodecError, Encoder
from m17bench.codec.wavio import prepare_pcm, read_wav
from m17bench.store.paths import PathError, inside
from m17bench.store.recordings import RecordingStore, load_stream
from m17bench.streams.analysis import codec_frames
from m17bench.streams.assembler import Stream

PAYLOAD_BYTES = 2 * FRAME_BYTES  # 16
FRAME_S = 0.04  # one stream payload
MAX_UPLOAD = 20 * 1024 * 1024
C2_HEADER_BYTES = 7  # the header c2enc writes in front of the frames of a .c2 file
MIN_PREFIX = 8
CARD = "clip.json"
PAYLOADS = "payloads.bin"
KINDS = ("wav", "c2", "payload", "recording", "builtin")
GAPS = ("skip", "silence")
BUILTINS = {  # name -> file in builtin_clips/ (see its README.md for sources and licences)
    "test_transmission": "test_transmission.c2",
    "ten_second_countdown": "ten_second_countdown.c2",
    "tone": "tone.c2",
    "sweep": "sweep.c2",
}
_HEX_RE = re.compile(r"[0-9a-f]{8,64}")


class ClipError(ValueError):
    """A clip that cannot be made or found; the message is in plain words for the user."""


@dataclass(frozen=True)
class Clip:
    id: str
    path: Path
    card: dict
    payloads: list[bytes]


def _resource(name: str) -> bytes:
    return resources.files("m17bench.store").joinpath("builtin_clips", name).read_bytes()


@cache
def _silence_frame() -> bytes:
    frame = _resource("silence.c2")
    if len(frame) != FRAME_BYTES:
        raise RuntimeError("builtin_clips/silence.c2 must be one 8-byte frame")
    return frame


SILENCE_FRAME: bytes = _silence_frame()  # one steady-state Codec 2 3200 frame of silence


def _clip_id(payloads: list[bytes]) -> str:
    return hashlib.sha256(b"".join(payloads)).hexdigest()


def _utc_now() -> str:
    return datetime.now(tz=UTC).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _pair(frames: list[bytes]) -> list[bytes]:
    """8-byte frames to 16-byte payloads, an odd last frame padded with ``SILENCE_FRAME``."""
    if len(frames) % 2:
        frames = [*frames, SILENCE_FRAME]
    return [frames[i] + frames[i + 1] for i in range(0, len(frames), 2)]


def _split(data: bytes, size: int) -> list[bytes]:
    return [data[i : i + size] for i in range(0, len(data), size)]


def frames_from_c2(data: bytes, name: str = "the file") -> list[bytes]:
    """The 8-byte frames of a ``.c2`` file, with or without the 7-byte header."""
    rem = len(data) % FRAME_BYTES
    if rem == C2_HEADER_BYTES:
        data = data[C2_HEADER_BYTES:]
    elif rem:
        raise ClipError(
            f"{name}: {len(data)} bytes is not whole 8-byte Codec 2 frames (with or without a 7-byte header)"
        )
    if not data:
        raise ClipError(f"{name}: no Codec 2 frames")
    return _split(data, FRAME_BYTES)


def payloads_from_stream(stream: Stream, *, gaps: str = "skip") -> list[bytes]:
    """The voice payloads of ``stream`` in slot order; a missing slot is left out (``skip``) or silent (``silence``)."""
    if gaps not in GAPS:
        raise ClipError(f"gaps must be one of {', '.join(GAPS)}, not {gaps!r}")
    frames = codec_frames(stream)
    out: list[bytes] = []
    for i in range(0, len(frames), 2):
        a, b = frames[i], frames[i + 1]
        if a is None or b is None:
            if gaps == "silence":
                out.append(SILENCE_FRAME * 2)
        else:
            out.append(a + b)
    return out


def encode_wav(path: Path, encoder: Encoder, *, normalise: bool = True) -> list[bytes]:
    """Payloads for a WAV file: read, resample to 8 kHz, normalise, encode and pair."""
    try:
        rate, samples = read_wav(path)
        pcm = prepare_pcm(samples, rate, normalise=normalise)
    except ValueError as exc:
        raise ClipError(f"{Path(path).name}: {exc}") from None
    try:
        payloads = encode_payloads(pcm, encoder)
    except CodecError as exc:
        raise ClipError(f"{Path(path).name}: the {encoder.name} encoder failed: {exc}") from None
    if not payloads:
        raise ClipError(f"{Path(path).name}: no audio to encode")
    return payloads


def encode_payloads(pcm: bytes, encoder: Encoder) -> list[bytes]:
    """Payloads for s16le 8 kHz ``pcm`` (whole 40 ms blocks give an even frame count). Raises ``CodecError``."""
    if encoder.name == "c2fx":
        # The c2fx encoder runs one frame behind: its first frame is start-up silence, and one more frame of zeros
        # drains the last real frame.
        frames = encoder.encode_pcm(pcm + bytes(2 * FRAME_SAMPLES))[1:]
    else:
        frames = encoder.encode_pcm(pcm)
    return _pair(frames)


class ClipStore:
    """Clips under ``<data_dir>/clips``. Ids are the sha256 of the joined payloads; a prefix of 8 or more finds one."""

    def __init__(self, data_dir: Path) -> None:
        self.data_dir = Path(data_dir)
        self.root = self.data_dir / "clips"

    # -- add --------------------------------------------------------------------------------------------------------

    def add(self, payloads: list[bytes], *, name: str, kind: str, source: str, extra: dict | None = None) -> Clip:
        """Store ``payloads`` (or return the clip already holding them, first card kept)."""
        if kind not in KINDS:
            raise ClipError(f"unknown clip kind {kind!r}")
        if not payloads:
            raise ClipError(f"{name}: no voice frames")
        for i, p in enumerate(payloads):
            if len(p) != PAYLOAD_BYTES:
                raise ClipError(f"{name}: payload {i} is {len(p)} bytes, expected {PAYLOAD_BYTES}")
        clip_id = _clip_id(payloads)
        folder = self.root / clip_id
        if (folder / CARD).is_file():
            return self._load(folder)
        card = {
            "id": clip_id,
            "name": name,
            "kind": kind,
            "source": source,
            "frames": len(payloads),
            "duration_s": round(len(payloads) * FRAME_S, 3),
            "added_utc": _utc_now(),
            "encoder": None,
            "normalised": None,
            "gaps": None,
            **(extra or {}),
        }
        self.root.mkdir(parents=True, exist_ok=True)
        partial = self.root / f"{clip_id}.partial-{os.getpid()}"
        shutil.rmtree(partial, ignore_errors=True)
        partial.mkdir()
        (partial / PAYLOADS).write_bytes(b"".join(payloads))
        (partial / CARD).write_text(json.dumps(card, indent=2) + "\n", encoding="utf-8")
        try:
            partial.rename(folder)
        except OSError:  # another writer got there first; theirs is the same content
            shutil.rmtree(partial, ignore_errors=True)
        return self._load(folder)

    def add_file(self, path: Path, *, encoder: Encoder | None, normalise: bool = True) -> Clip:
        """A clip from a ``.wav`` (needs ``encoder``), ``.c2`` or ``.bin`` file, chosen by suffix."""
        path = Path(path).expanduser()
        if not path.is_file():
            raise ClipError(f"{path}: no such file")
        size = path.stat().st_size
        if size > MAX_UPLOAD:
            raise ClipError(f"{path.name}: {size} bytes is over the {MAX_UPLOAD // (1024 * 1024)} MB limit")
        suffix = path.suffix.lower()
        if suffix == ".wav":
            if encoder is None:
                raise ClipError("no encoder: a WAV file needs the c2fx CLI or libcodec2 (see `m17bench decoders`)")
            payloads = encode_wav(path, encoder, normalise=normalise)
            extra = {"encoder": {"name": encoder.name, "version": encoder.version}, "normalised": normalise}
            return self.add(payloads, name=path.stem, kind="wav", source=path.name, extra=extra)
        data = self._read(path)
        if suffix == ".c2":
            return self.add(_pair(frames_from_c2(data, path.name)), name=path.stem, kind="c2", source=path.name)
        if suffix == ".bin":
            if not data or len(data) % PAYLOAD_BYTES:
                raise ClipError(f"{path.name}: {len(data)} bytes is not whole 16-byte voice payloads")
            return self.add(_split(data, PAYLOAD_BYTES), name=path.stem, kind="payload", source=path.name)
        raise ClipError(f"{path.name}: expected a .wav, .c2 or .bin file")

    def add_recording(self, rec_id: str, recordings: RecordingStore, *, gaps: str = "skip") -> Clip:
        """A clip of a recording's voice payloads."""
        try:
            folder = recordings.path_of(rec_id)
        except KeyError:
            raise ClipError(f"no recording {rec_id!r} in {recordings.root}") from None
        try:
            stream = load_stream(folder)
        except (OSError, ValueError, KeyError) as exc:
            raise ClipError(f"recording {rec_id}: {exc}") from None
        payloads = payloads_from_stream(stream, gaps=gaps)
        if not payloads:
            raise ClipError(f"recording {rec_id} holds no voice frames")
        return self.add(payloads, name=rec_id, kind="recording", source=f"rec:{rec_id}", extra={"gaps": gaps})

    def builtin(self, name: str) -> Clip:
        """A built-in clip, stored on first use."""
        if name not in BUILTINS:
            raise ClipError(f"no built-in clip {name!r} (built-ins: {', '.join(BUILTINS)})")
        payloads = _pair(frames_from_c2(_resource(BUILTINS[name]), name))
        return self.add(payloads, name=name, kind="builtin", source=f"builtin:{name}")

    # -- find -------------------------------------------------------------------------------------------------------

    def get(self, id_or_prefix: str) -> Clip:
        """The clip with this id, or the one id starting with this prefix (8 or more hex digits)."""
        key = (id_or_prefix or "").lower()
        if not _HEX_RE.fullmatch(key):
            raise ClipError(f"{id_or_prefix!r} is not a clip id (8 to 64 hex digits)")
        matches = [p for p in self._dirs() if p.name.startswith(key)]
        if not matches:
            raise ClipError(f"no clip {id_or_prefix!r} in {self.root}")
        if len(matches) > 1:
            raise ClipError(f"clip prefix {id_or_prefix!r} matches {len(matches)} clips; give more digits")
        return self._load(matches[0])

    def list(self) -> list[dict]:
        """Every clip card: the built-ins first (whether stored yet or not), then stored clips, newest first."""
        stored = {}
        for folder in self._dirs():
            try:
                stored[folder.name] = json.loads((folder / CARD).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
        builtins = []
        for name, file in BUILTINS.items():
            payloads = _pair(frames_from_c2(_resource(file), name))
            clip_id = _clip_id(payloads)
            card = stored.pop(clip_id, None) or {
                "id": clip_id,
                "name": name,
                "kind": "builtin",
                "source": f"builtin:{name}",
                "frames": len(payloads),
                "duration_s": round(len(payloads) * FRAME_S, 3),
                "added_utc": None,
                "encoder": None,
                "normalised": None,
                "gaps": None,
            }
            builtins.append(card)
        rest = sorted(stored.values(), key=lambda c: (c.get("added_utc") or "", c["id"]), reverse=True)
        return builtins + rest

    def resolve(self, spec: str, recordings: RecordingStore) -> Clip:
        """``builtin:NAME``, ``rec:ID`` (stored with gaps skipped) or a clip id or prefix (8 or more hex digits)."""
        spec = (spec or "").strip()
        if spec.startswith("builtin:"):
            return self.builtin(spec.removeprefix("builtin:"))
        if spec.startswith("rec:"):
            return self.add_recording(spec.removeprefix("rec:"), recordings)
        return self.get(spec)

    # -- internals --------------------------------------------------------------------------------------------------

    def _dirs(self) -> list[Path]:
        if not self.root.is_dir():
            return []
        return sorted(
            p for p in self.root.iterdir() if p.is_dir() and _HEX_RE.fullmatch(p.name) and (p / CARD).is_file()
        )

    def _load(self, folder: Path) -> Clip:
        try:
            folder = inside(self.root, folder.relative_to(self.root))
        except (PathError, ValueError):
            raise ClipError(f"{folder} is not a clip folder") from None
        try:
            card = json.loads((folder / CARD).read_text(encoding="utf-8"))
            data = (folder / PAYLOADS).read_bytes()
        except (ValueError, OSError) as exc:  # a damaged or unreadable clip: JSONDecodeError, UnicodeDecodeError, OSError
            raise ClipError(f"clip {folder.name} cannot be read: {exc}") from None
        if len(data) % PAYLOAD_BYTES:
            raise ClipError(f"clip {folder.name}: {PAYLOADS} is damaged")
        return Clip(folder.name, folder, card, _split(data, PAYLOAD_BYTES))

    @staticmethod
    def _read(path: Path) -> bytes:
        try:
            return path.read_bytes()
        except OSError as exc:
            raise ClipError(f"{path.name}: {exc.strerror or exc}") from None
