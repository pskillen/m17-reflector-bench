"""Link states, status snapshots and timers shared by every link kind."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class LinkState(StrEnum):
    IDLE = "idle"
    LINKING = "linking"
    LINKED = "linked"
    RELINKING = "relinking"
    REFUSED = "refused"
    STOPPED = "stopped"


@dataclass(frozen=True)
class LinkTimers:
    """Link timing in seconds. The defaults follow Part II; tests pass scaled-down values."""

    retry_s: float = 5.0  # first wait before resending an unanswered LSTN/CONN; doubles on each silence
    retry_max_s: float = 300.0  # the longest wait between resends
    silent_tries: int = 3  # unanswered LSTNs before trying CONN (with lstn_fallback), and CONNs before LSTN again
    pong_s: float = 10.0  # our own keep-alive PONG
    dead_s: float = 30.0  # nothing received for this long: the link is dead
    disc_retry_s: float = 1.0  # resend DISC until acknowledged
    disc_tries: int = 5


@dataclass(frozen=True)
class LinkStatus:
    """A snapshot of one link. Field names are API names."""

    id: str
    state: LinkState
    mode: str | None  # "listen" | "conn-fallback" | "talk"
    host: str
    port: int
    module: str
    callsign: str
    designation: str | None
    relinks: int
    last_packet_mono_ns: int | None
    refused_reason: str | None
    peer_address: str | None = None  # the reflector's resolved address
    fallback_reason: str | None = None  # why a conn-fallback link is not listen-only
