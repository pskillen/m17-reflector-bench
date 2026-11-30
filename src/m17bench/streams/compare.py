"""Frame-by-frame compare of two streams' payloads, e.g. what we sent against what came back.

Each side is a list of ``(slot, payload16)`` pairs. Trailer handling is the caller's: pass only in-sequence frames.
``Side`` turns what a command or request names (a stream, or bare codec frames) into those pairs.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass

from m17bench.streams.analysis import IN_SEQUENCE, classify_packets, codec_frames
from m17bench.streams.assembler import Stream

HALF = 8


@dataclass
class Side:
    """One side of a compare: a stream (a recording, an ``.m17s``) or bare 8-byte codec frames (a clip, a ``.c2``)."""

    name: str
    stream: Stream | None = None
    frames: list[bytes] | None = None  # 8-byte codec frames

    def codec_frames(self) -> list[bytes | None]:
        """Every codec frame in slot order, ``None`` for a lost one (what a decoder is given)."""
        return codec_frames(self.stream) if self.stream is not None else list(self.frames or [])

    def payloads(self, *, include_trailers: bool = False) -> list[tuple[int, bytes]]:
        """``(slot, payload16)`` pairs; trailers, when asked for, follow the last slot. ``ValueError`` when bare frames
        are an odd number."""
        if self.stream is None:
            frames = self.frames or []
            if len(frames) % 2:
                raise ValueError(f"{self.name}: an odd number of codec frames cannot pair into stream payloads")
            return [(i // 2, frames[i] + frames[i + 1]) for i in range(0, len(frames), 2)]
        pairs: list[tuple[int, bytes]] = []
        trailers: list[bytes] = []
        for pc in classify_packets(self.stream):
            payload = self.stream.packets[pc.index].packet.payload
            if pc.cls in IN_SEQUENCE:
                pairs.append((pc.slot, payload))
            elif pc.cls == "trailer" and include_trailers:
                trailers.append(payload)
        last = max((slot for slot, _ in pairs), default=-1)
        pairs.extend((last + 1 + i, payload) for i, payload in enumerate(trailers))
        return pairs


def _hamming(x: bytes, y: bytes) -> int:
    return sum((a ^ b).bit_count() for a, b in zip(x, y, strict=True))


def _best_offset(a: dict[int, bytes], b: dict[int, bytes]) -> int:
    """The offset (``b_slot = a_slot + offset``) that matches the most payloads; ties go to the smallest |offset|."""
    by_payload: dict[bytes, list[int]] = defaultdict(list)
    for slot, payload in b.items():
        by_payload[payload].append(slot)
    votes: Counter[int] = Counter()
    for slot, payload in a.items():
        for b_slot in by_payload.get(payload, ()):
            votes[b_slot - slot] += 1
    if not votes:
        return 0
    return min(votes, key=lambda off: (-votes[off], abs(off), off))


def compare(
    a: list[tuple[int, bytes]], b: list[tuple[int, bytes]], *, align: str = "fn", payloads: bool = False
) -> dict:
    """Compare two frame lists.

    ``align="fn"`` pairs equal slots; ``align="auto"`` first finds the offset that matches the most payloads.
    Returns the summary (``matched``, ``expected``, ``first_mismatch``, ``bit_errors``, ``offset``, ``whole``) plus
    ``frames``: one entry per slot (in ``a``'s numbering) with ``status`` ``equal``, ``differ`` (with ``bits``, the
    Hamming distance of each 8-byte half), ``missing_a`` or ``missing_b``. With ``payloads`` each entry also has
    ``a`` and ``b``, the two payloads in hex (``None`` where missing).
    """
    if align not in ("fn", "auto"):
        raise ValueError(f"align is 'fn' or 'auto', got {align!r}")
    side_a: dict[int, bytes] = {}
    for slot, payload in a:
        side_a.setdefault(slot, bytes(payload))
    side_b: dict[int, bytes] = {}
    for slot, payload in b:
        side_b.setdefault(slot, bytes(payload))
    offset = _best_offset(side_a, side_b) if align == "auto" else 0
    shifted_b = {slot - offset: payload for slot, payload in side_b.items()}

    frames = []
    matched = bit_errors = 0
    first_mismatch = None
    for slot in sorted(side_a.keys() | shifted_b.keys()):
        pa, pb = side_a.get(slot), shifted_b.get(slot)
        if pa is None:
            entry = {"slot": slot, "status": "missing_a"}
        elif pb is None:
            entry = {"slot": slot, "status": "missing_b"}
        elif pa == pb:
            entry = {"slot": slot, "status": "equal"}
            matched += 1
        else:
            bits = [_hamming(pa[:HALF], pb[:HALF]), _hamming(pa[HALF:], pb[HALF:])]
            bit_errors += sum(bits)
            entry = {"slot": slot, "status": "differ", "bits": bits}
        if payloads:
            entry["a"] = pa.hex() if pa is not None else None
            entry["b"] = pb.hex() if pb is not None else None
        if entry["status"] != "equal" and first_mismatch is None:
            first_mismatch = slot
        frames.append(entry)

    shorter = side_a if len(side_a) <= len(shifted_b) else shifted_b
    other = shifted_b if shorter is side_a else side_a
    whole = bool(shorter) and all(other.get(slot) == payload for slot, payload in shorter.items())
    return {
        "matched": matched,
        "expected": len(frames),
        "first_mismatch": first_mismatch,
        "bit_errors": bit_errors,
        "offset": offset,
        "whole": whole,
        "frames": frames,
    }
