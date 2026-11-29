"""Builders for stream tests: made-up calls, hand-set arrival times."""

from __future__ import annotations

from m17bench.protocol.address import encode_callsign
from m17bench.protocol.lsd import VOICE_3200, Lsd
from m17bench.protocol.packets import StreamPacket
from m17bench.streams.assembler import Arrival, Received, Stream

PEER = ("192.0.2.1", 17000)
LSD = Lsd(dst=0xFFFFFFFFFFFF, src=encode_callsign("N0CALL"), type=VOICE_3200, meta=bytes(14))
SIGNED_LSD = Lsd(dst=0xFFFFFFFFFFFF, src=encode_callsign("N0CALL"), type=VOICE_3200 | 0x0800, meta=bytes(14))
MS = 1_000_000
UTC0 = 1_795_967_132_086_793_000  # 2026-11-29T15:45:32.086793Z


def payload(fn: int, salt: int = 0) -> bytes:
    return bytes(((fn * 7 + i + salt) & 0xFF) for i in range(16))


def packet(fn: int, *, sid: int = 0xAC2B, lsd: Lsd = LSD, data: bytes | None = None) -> StreamPacket:
    return StreamPacket.build(sid, lsd, fn, data if data is not None else payload(fn & 0x7FFF))


def corrupt(p: StreamPacket) -> StreamPacket:
    return StreamPacket(p.sid, p.lsd, p.fn, p.payload, p.crc ^ 0x0001)


def arrival(p: StreamPacket, t_ms: float, peer: tuple[str, int] = PEER) -> Arrival:
    t = int(t_ms * MS)
    return Arrival(p.to_bytes(), peer, t, UTC0 + t)


def make_stream(items: list[tuple[StreamPacket, float]], *, peer=PEER, ended_by: str | None = "end_bit") -> Stream:
    sid = items[0][0].sid if items else 0xAC2B
    return Stream("m17-m17", peer, sid, [Received(arrival(p, t, peer), p) for p, t in items], ended_by)


def clean(n: int = 78, *, trailer: bool = True, start: int = 0) -> list[tuple[StreamPacket, float]]:
    """``n`` frames 40 ms apart, the last with the end bit, then (optionally) a ``0x8000`` trailer 5 ms later."""
    items = [(packet(start + i if i < n - 1 else (start + i) | 0x8000), i * 40.0) for i in range(n)]
    if trailer:
        items.append((packet(0x8000), (n - 1) * 40.0 + 5))
    return items
