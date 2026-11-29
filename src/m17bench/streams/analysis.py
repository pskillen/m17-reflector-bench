"""Per-packet classes and codec frames for one assembled stream.

See docs/reference/report.md for the classes table.
"""

from __future__ import annotations

from dataclasses import dataclass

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
