"""Per-packet classes, codec frames and the schema-1 report for one assembled stream.

See docs/reference/report.md for the classes table.
"""

from __future__ import annotations

import itertools
import statistics
from dataclasses import dataclass
from datetime import UTC, datetime

from m17bench.protocol.lsd import MetaTextCollector, decode_meta
from m17bench.protocol.packets import FN_MASK
from m17bench.streams.assembler import Stream

FN_MODULUS = FN_MASK + 1  # 0x8000: frame numbers wrap 0x7FFF -> 0
SUPERFRAME = 6  # the LSD may change (META only) every 6 frames
AUTH_FN = 0x7FFB
SIG_FNS = (0x7FFC, 0x7FFD, 0x7FFE, 0xFFFF)  # raw FN values, end bit included on the last
CODEC_FRAME_LEN = 8

CLASSES = ("ok", "wrap", "gap", "repeat", "conflict", "late", "crc_fail", "trailer", "auth", "sig")
IN_SEQUENCE = ("ok", "wrap", "gap", "late")  # classes whose payload fills a slot


@dataclass(frozen=True)
class PacketClass:
    """The class of one received packet.

    ``slot`` is the unwrapped frame index (monotonic across ``0x7FFF`` -> 0); ``None`` for trailers, auth and sig.
    ``missing`` lists the frame numbers a ``gap`` skipped. ``lsd_change`` marks a packet whose LSD differs from the
    previous good packet's; ``lsd_change_illegal`` when more than META changed or the slot is off a superframe
    boundary.
    """

    index: int
    fn: int
    frame_number: int
    cls: str
    slot: int | None
    missing: tuple[int, ...] = ()
    lsd_change: bool = False
    lsd_change_illegal: bool = False


def _nearest_slot(frame_number: int, highest: int) -> int:
    base = highest - highest % FN_MODULUS
    candidates = [
        c for c in (base + frame_number - FN_MODULUS, base + frame_number, base + frame_number + FN_MODULUS) if c >= 0
    ]
    return min(candidates, key=lambda c: abs(c - highest))


def _is_last_frame_repeat(seen: dict[int, bytes], frame_number: int, highest: int | None, payload: bytes) -> bool:
    """A re-sent copy of the end-bit frame itself is a repeat, not a trailer."""
    if highest is None or _nearest_slot(frame_number, highest) != highest:
        return False
    return seen.get(highest) == payload


def classify_packets(stream: Stream) -> list[PacketClass]:
    """One ``PacketClass`` per received packet, in arrival order."""
    signed = bool(stream.packets) and stream.packets[0].packet.lsd.stream_type.signed
    seen: dict[int, bytes] = {}
    highest: int | None = None
    end_seen = False
    current_lsd = None
    out: list[PacketClass] = []
    for index, received in enumerate(stream.packets):
        packet = received.packet
        fn, frame_number = packet.fn, packet.frame_number
        missing: tuple[int, ...] = ()
        lsd_change = illegal = False
        slot: int | None = None

        if not packet.crc_ok:
            cls = "crc_fail"
            slot = frame_number if highest is None else _nearest_slot(frame_number, highest)
        elif signed and fn == AUTH_FN:
            cls = "auth"
        elif signed and fn in SIG_FNS:
            cls = "sig"
        elif (
            packet.last
            and not _is_last_frame_repeat(seen, frame_number, highest, packet.payload)
            and (
                end_seen
                or (frame_number == 0 and highest is not None)
                or (highest is not None and _nearest_slot(frame_number, highest) <= highest)
            )
        ):
            cls = "trailer"
        else:
            slot = frame_number if highest is None else _nearest_slot(frame_number, highest)
            if slot in seen:
                cls = "repeat" if seen[slot] == packet.payload else "conflict"
            elif highest is not None and slot < highest:
                cls = "late"
            elif highest is not None and slot > highest + 1:
                cls = "gap"
                missing = tuple(s % FN_MODULUS for s in range(highest + 1, slot) if s not in seen)
            else:
                cls = "wrap" if slot > 0 and slot % FN_MODULUS == 0 else "ok"
            if cls in IN_SEQUENCE:
                seen[slot] = packet.payload
                highest = slot if highest is None else max(highest, slot)

        if packet.crc_ok and cls not in ("auth", "sig"):
            if current_lsd is not None and packet.lsd != current_lsd:
                lsd_change = True
                meta_only = (packet.lsd.dst, packet.lsd.src, packet.lsd.type) == (
                    current_lsd.dst,
                    current_lsd.src,
                    current_lsd.type,
                )
                illegal = not meta_only or slot is None or slot % SUPERFRAME != 0
            current_lsd = packet.lsd

        if packet.last and packet.crc_ok:
            end_seen = True
        out.append(PacketClass(index, fn, frame_number, cls, slot, missing, lsd_change, illegal))
    return out


def codec_frames(stream: Stream, *, decode_bad: bool = False) -> list[bytes | None]:
    """Two 8-byte codec frames per slot, from the first to the last in-sequence slot; ``None`` where none is usable.

    Repeats count once, a conflict keeps the first payload, trailers/auth/sig are left out. A slot whose only copy
    failed its CRC gives ``None, None`` unless ``decode_bad``.
    """
    classes = classify_packets(stream)
    good: dict[int, bytes] = {}
    bad: dict[int, bytes] = {}
    for pc in classes:
        payload = stream.packets[pc.index].packet.payload
        if pc.cls in IN_SEQUENCE:
            good.setdefault(pc.slot, payload)
        elif pc.cls == "crc_fail" and pc.slot is not None:
            bad.setdefault(pc.slot, payload)
    if not good:
        return []
    frames: list[bytes | None] = []
    for slot in range(min(good), max(good) + 1):
        payload = good.get(slot)
        if payload is None and decode_bad:
            payload = bad.get(slot)
        if payload is None:
            frames.extend((None, None))
        else:
            frames.extend((payload[:CODEC_FRAME_LEN], payload[CODEC_FRAME_LEN:]))
    return frames


SCHEMA = 1
SLOT_NS = 40_000_000  # one stream frame
LATE_NS = 60_000_000  # a frame later than this after its slot counts as late


def _percentile(sorted_values: list[float], q: float) -> float:
    """Linear-interpolated percentile of an already sorted list (``q`` in 0-100)."""
    if len(sorted_values) == 1:
        return sorted_values[0]
    pos = (len(sorted_values) - 1) * q / 100
    low = int(pos)
    high = min(low + 1, len(sorted_values) - 1)
    return sorted_values[low] + (sorted_values[high] - sorted_values[low]) * (pos - low)


def _utc_iso(t_utc_ns: int) -> str:
    seconds, ns = divmod(t_utc_ns, 1_000_000_000)
    stamp = datetime.fromtimestamp(seconds, tz=UTC).strftime("%Y-%m-%dT%H:%M:%S")
    return f"{stamp}.{ns // 1000:06d}Z"


def _fn_list(slots: list[int]) -> str:
    return ", ".join(str(s % FN_MODULUS) for s in slots)


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def _meta_json(stream: Stream, classes: list[PacketClass]) -> dict:
    good = [stream.packets[pc.index].packet for pc in classes if pc.cls in IN_SEQUENCE]
    if not good:
        return {"kind": "unknown"}
    first = good[0].lsd
    described = decode_meta(first.stream_type, first.meta)
    if described["kind"] != "text":
        return {"kind": described["kind"], "hex": described["hex"]}
    collector = MetaTextCollector()
    for p in good:
        collector.feed(p.lsd.meta)
    return {"kind": "text", "text": collector.text}


def analyse(stream: Stream, *, module: str | None, synthetic_timing: bool = False, own_call: str | None = None) -> dict:
    """Report schema 1 for one stream, without ``id``, ``files`` and ``decoders`` (the store adds those).

    ``synthetic_timing`` is for imports with no real arrival times: ``timing`` is ``null`` and ``duration_s`` comes
    from the frame count. ``own_call`` sets ``self`` when the stream's source is our own callsign.
    """
    classes = classify_packets(stream)
    first_packet = stream.packets[0].packet if stream.packets else None
    lsd = first_packet.lsd if first_packet else None
    stream_type = lsd.stream_type if lsd else None

    first_seen: dict[int, int] = {}  # slot -> packet index of its first in-sequence copy
    counts = dict.fromkeys(("repeat", "conflict", "late", "crc_fail", "trailer", "auth", "sig"), 0)
    lsd_changes = lsd_changes_illegal = 0
    for pc in classes:
        if pc.cls in IN_SEQUENCE:
            first_seen.setdefault(pc.slot, pc.index)
        if pc.cls in counts:
            counts[pc.cls] += 1
        lsd_changes += pc.lsd_change
        lsd_changes_illegal += pc.lsd_change_illegal

    if first_seen:
        first_slot, last_slot = min(first_seen), max(first_seen)
        expected = last_slot - first_slot + 1
        missing = [s for s in range(first_slot, last_slot + 1) if s not in first_seen]
        first_fn, last_fn = first_slot % FN_MODULUS, last_slot % FN_MODULUS
    else:
        expected, missing, first_fn, last_fn = 0, [], None, None

    frames = {
        "first_fn": first_fn,
        "last_fn": last_fn,
        "expected": expected,
        "ok": len(first_seen),
        "missing": [s % FN_MODULUS for s in missing],
        "repeats": counts["repeat"],
        "conflicts": counts["conflict"],
        "late": counts["late"],
        "crc_fail": counts["crc_fail"],
        "trailer": counts["trailer"],
        "lsd_changes": lsd_changes,
        "lsd_changes_illegal": lsd_changes_illegal,
        "auth": counts["auth"],
        "sig": counts["sig"],
    }

    timing = None
    late_slots: list[int] = []
    if not synthetic_timing and len(stream.packets) >= 2:
        times = [r.arrival.t_mono_ns for r in stream.packets]
        gaps = sorted((b - a) / 1e6 for a, b in itertools.pairwise(times))
        origin_ns = times[0]
        origin_slot = next((pc.slot for pc in classes if pc.slot is not None), None)
        if origin_slot is not None:
            for slot, index in sorted(first_seen.items()):
                due = origin_ns + (slot - origin_slot) * SLOT_NS
                if times[index] - due > LATE_NS:
                    late_slots.append(slot)
        timing = {
            "interarrival_ms": {
                "mean": round(statistics.fmean(gaps), 1),
                "p50": round(statistics.median(gaps), 1),
                "p95": round(_percentile(gaps, 95), 1),
                "max": round(gaps[-1], 1),
            },
            "late_frames": len(late_slots),
        }

    if synthetic_timing or not stream.packets:
        duration_s = round(expected * SLOT_NS / 1e9, 3)
    else:
        duration_s = round((stream.last_arrival.t_mono_ns - stream.first_arrival.t_mono_ns) / 1e9, 3)

    reasons = []
    if missing:
        reasons.append(f"{_plural(len(missing), 'frame')} missing: {_fn_list(missing)}")
    if counts["conflict"]:
        reasons.append(f"{_plural(counts['conflict'], 'frame')} repeated with a different payload")
    if counts["crc_fail"]:
        reasons.append(f"{_plural(counts['crc_fail'], 'packet')} failed the CRC")
    if counts["late"]:
        reasons.append(f"{_plural(counts['late'], 'frame')} arrived out of order")
    if late_slots:
        reasons.append(f"{_plural(len(late_slots), 'frame')} more than 60 ms late: {_fn_list(late_slots)}")
    if not first_seen:
        reasons.append("no frames received")

    src = lsd.src_call if lsd else None
    return {
        "schema": SCHEMA,
        "link": stream.link,
        "module": module,
        "sid": f"{stream.sid & 0xFFFF:04x}",
        "src": src,
        "dst": lsd.dst_call if lsd else None,
        "type": None
        if stream_type is None
        else {
            "raw": f"0x{stream_type.raw:04X}",
            "mode": stream_type.mode,
            "data": stream_type.data,
            "encryption": stream_type.encryption,
            "can": stream_type.can,
            "signed": stream_type.signed,
        },
        "meta": _meta_json(stream, classes),
        "started_utc": _utc_iso(stream.first_arrival.t_utc_ns) if stream.packets else None,
        "duration_s": duration_s,
        "ended_by": stream.ended_by,
        "packets": len(stream.packets),
        "frames": frames,
        "timing": timing,
        "self": own_call is not None and src == own_call,
        "verdict": {"whole": not reasons, "reasons": reasons},
    }
