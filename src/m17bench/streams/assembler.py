"""Group received stream packets into streams, keyed by (peer, SID).

Time comes only from ``Arrival`` and ``tick``: the assembler never reads a clock, so tests are deterministic.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from m17bench.protocol.packets import StreamPacket

_NS = 1_000_000_000


@dataclass(frozen=True)
class Arrival:
    """One received datagram with its monotonic and wall-clock arrival times in nanoseconds."""

    datagram: bytes
    peer: tuple[str, int]
    t_mono_ns: int
    t_utc_ns: int


@dataclass(frozen=True)
class Received:
    arrival: Arrival
    packet: StreamPacket


@dataclass
class Stream:
    """One stream as received. ``ended_by`` is ``None`` while open, then end_bit, timeout, new_sid or stopped."""

    link: str
    peer: tuple[str, int]
    sid: int
    packets: list[Received] = field(default_factory=list)
    ended_by: str | None = None

    @property
    def first_arrival(self) -> Arrival:
        return self.packets[0].arrival

    @property
    def last_arrival(self) -> Arrival:
        return self.packets[-1].arrival


@dataclass(frozen=True)
class AssemblerOutput:
    opened: Stream | None
    closed: list[Stream]


@dataclass
class _Open:
    stream: Stream
    last_ns: int
    end_ns: int | None = None


class Assembler:
    """Feed stream packets in arrival order; get streams back as they open and close."""

    def __init__(self, link: str, *, stream_timeout_s: float = 2.0, end_grace_s: float = 0.3) -> None:
        self.link = link
        self._timeout_ns = int(stream_timeout_s * _NS)
        self._grace_ns = int(end_grace_s * _NS)
        self._open: dict[tuple[tuple[str, int], int], _Open] = {}

    def feed(self, arrival: Arrival, packet: StreamPacket) -> AssemblerOutput:
        closed = self.tick(arrival.t_mono_ns)
        for key in [k for k in self._open if k[0] == arrival.peer and k[1] != packet.sid]:
            closed.append(self._close(key, "end_bit" if self._open[key].end_ns is not None else "new_sid"))
        key = (arrival.peer, packet.sid)
        opened = None
        state = self._open.get(key)
        if state is None:
            state = _Open(Stream(self.link, arrival.peer, packet.sid), arrival.t_mono_ns)
            self._open[key] = state
            opened = state.stream
        state.stream.packets.append(Received(arrival, packet))
        state.last_ns = arrival.t_mono_ns
        if packet.last and state.end_ns is None:
            state.end_ns = arrival.t_mono_ns
        return AssemblerOutput(opened=opened, closed=closed)

    def tick(self, t_mono_ns: int) -> list[Stream]:
        """Close streams whose end grace has passed (``end_bit``) or that have been silent too long (``timeout``)."""
        closed = []
        for key, state in list(self._open.items()):
            if state.end_ns is not None and t_mono_ns - state.end_ns > self._grace_ns:
                closed.append(self._close(key, "end_bit"))
            elif t_mono_ns - state.last_ns > self._timeout_ns:
                closed.append(self._close(key, "timeout"))
        return closed

    def flush(self) -> list[Stream]:
        """Close everything: ``end_bit`` for streams already ending, ``stopped`` for the rest."""
        return [
            self._close(key, "end_bit" if s.end_ns is not None else "stopped") for key, s in list(self._open.items())
        ]

    def active(self) -> list[Stream]:
        return [state.stream for state in self._open.values()]

    def _close(self, key: tuple[tuple[str, int], int], reason: str) -> Stream:
        stream = self._open.pop(key).stream
        stream.ended_by = reason
        return stream
