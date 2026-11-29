"""The transmit guard: the one gate every stream the bench sends must pass (repo hard rule 3).

``Guard`` holds the interlocks (callsign, arming, public targets, busy module, length, spacing, duty, one sender at a
time, a linked target) and the only stream write in the package, ``Guard._write``. A caller asks for a ``Permit`` with
``acquire``, hands each packet to ``transmit`` and ends with ``release``. Time comes from an injected clock and sleep,
so every rule is testable without waiting. Nothing about arming is stored: a new guard is always disarmed.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from m17bench.config import default_tx
from m17bench.links.client import _CALLSIGN_RE
from m17bench.netaddr import is_lan_or_loopback
from m17bench.protocol.address import AddressError, encode_callsign
from m17bench.protocol.packets import PACKET_MAGIC, STREAM_LEN, STREAM_MAGIC, PacketError, StreamPacket

FRAME_S = 0.04
FRAMES_PER_S = 25
_POLL_S = 0.1
_EPS = 1e-9

REFUSAL_CODES: tuple[str, ...] = (
    "no_callsign",
    "bad_callsign",
    "disarmed",
    "public_unacknowledged",
    "module_busy",
    "too_long",
    "too_soon",
    "duty_limit",
    "busy_sending",
    "link_not_ready",
)
# ``transmit`` refuses a packet that does not fit its permit with this code. It is not an interlock: a correct sender
# never meets it.
PACKET_REFUSED = "bad_packet"


class Refusal(Exception):
    """A transmission the guard will not allow. ``code`` is one of ``REFUSAL_CODES`` (or ``PACKET_REFUSED`` from
    ``transmit``); the message says, in plain words, what to do about it."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class WaitCancelled(Exception):
    """``Guard.stop`` ended a send that was still waiting for the module: nothing was sent."""


class TxState(StrEnum):
    DISARMED = "disarmed"
    ARMED = "armed"
    WAITING_FOR_MODULE = "waiting_for_module"
    TRANSMITTING = "transmitting"
    COOLING_DOWN = "cooling_down"


@dataclass(frozen=True)
class TxLimits:
    """The fixed limits. They are constants, not config; tests pass smaller ones."""

    spacing_s: float = 5.0
    duty_fraction: float = 0.25
    duty_window_s: float = 600.0
    max_per_hour: int = 40
    busy_quiet_s: float = 1.0
    busy_wait_s: float = 10.0


@dataclass(frozen=True)
class Target:
    """Where a stream goes.

    ``host`` is the configured reflector host and ``address`` the numeric address it resolved to (None when unknown,
    which counts as public). ``endpoint()`` gives ``(transport, peer)`` while the link is linked in talk mode, else
    None. ``activity()`` gives (a stream is open on the module, ``clock()`` when the module was last heard or None).
    ``designation()`` gives the reflector's designation from its pings (``M17-TST``), None until one is heard.
    """

    link_id: str
    module: str
    host: str
    address: str | None
    endpoint: Callable[[], tuple[Any, tuple] | None]
    activity: Callable[[], tuple[bool, float | None]]
    designation: Callable[[], str | None] = lambda: None


@dataclass
class Permit:
    """Leave to send one stream: ``max_frames`` packets with ``sid`` and SRC ``callsign``, frame numbers from 0."""

    id: str
    target: Target
    callsign: str
    sid: int
    max_frames: int
    sent: int = 0
    stopping: bool = False
    released: bool = False
    ended: bool = False  # the end-bit packet has been written
    peer: tuple[str, int] | None = None  # the reflector's address when the permit was taken, for the recording


@dataclass
class _Sent:
    start: float
    end: float
    frames: int


def _utc(epoch_s: float) -> str:
    return datetime.fromtimestamp(epoch_s, UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


class Guard:
    """The transmit gate. One permit at a time across every link; see the module docstring."""

    def __init__(
        self,
        tx_cfg: dict,
        *,
        operator: Callable[[], str | None],
        limits: TxLimits = TxLimits(),  # frozen, so one shared default is safe
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
        on_change: Callable[[dict], None] | None = None,
    ) -> None:
        self._cfg = tx_cfg
        self._operator = operator
        self.limits = limits
        self._clock = clock
        self._sleep = sleep
        self._on_change = on_change
        self._armed_until: float | None = None
        self._armed_until_utc: str | None = None
        self._current: Permit | None = None
        self._waiting: str | None = None  # the send id waiting for its module or link
        self._wait_cancelled = False  # ``stop`` was asked while waiting
        self._started: float | None = None
        self._last_end: float | None = None
        self._history: list[_Sent] = []
        self._last_emitted: tuple | None = None

    # -- config ---------------------------------------------------------------------------------------------------

    def _setting(self, key: str) -> Any:
        return self._cfg.get(key, default_tx()[key])

    def _max_frames(self) -> int:
        return round(float(self._setting("max_stream_s")) * FRAMES_PER_S)

    def _public_ok(self) -> list[str]:
        return [str(h).strip().lower() for h in self._setting("public_ok")]

    # -- interlocks -----------------------------------------------------------------------------------------------

    def _callsign(self, override: str | None) -> str:
        raw = override if override is not None else self._operator()
        if raw is None or not str(raw).strip():
            raise Refusal("no_callsign", "no callsign is set: set operator_callsign in config, or give one per send")
        call = str(raw).strip().upper()
        if not _CALLSIGN_RE.fullmatch(call):
            raise Refusal("bad_callsign", f"{raw!r} is not a callsign a reflector accepts: fix the callsign")
        try:
            encode_callsign(call)
        except AddressError as exc:
            raise Refusal(
                "bad_callsign", f"{raw!r} cannot be sent as an M17 address ({exc}): fix the callsign"
            ) from None
        return call

    def _is_armed(self, now: float) -> bool:
        return self._armed_until is not None and now < self._armed_until

    def _require_armed(self, now: float) -> None:
        if not self._is_armed(now):
            raise Refusal("disarmed", "sending is disarmed: arm it first, then send within the arming window")

    def check(self, target: Target, *, frames: int, callsign: str | None = None) -> str:
        """Run every interlock except the busy module and the link; return the SRC callsign. Changes nothing."""
        if frames < 1:
            raise ValueError("a stream has at least one frame")
        now = self._clock()
        call = self._callsign(callsign)
        self._require_armed(now)
        local = bool(target.address) and is_lan_or_loopback(target.address)
        if not local and target.host.strip().lower() not in self._public_ok():
            raise Refusal(
                "public_unacknowledged",
                f"{target.host} is not on your LAN: add it to tx.public_ok in config to send to it",
            )
        max_frames = self._max_frames()
        if frames > max_frames:
            raise Refusal(
                "too_long",
                f"{frames * FRAME_S:.2f} s is longer than tx.max_stream_s ({max_frames * FRAME_S:g} s): send less",
            )
        if self._current is not None or self._waiting is not None:
            raise Refusal("busy_sending", "another stream is being sent: wait for it to finish, or stop it")
        if self._last_end is not None and now - self._last_end < self.limits.spacing_s - _EPS:
            wait = self.limits.spacing_s - (now - self._last_end)
            raise Refusal("too_soon", f"the last stream ended {now - self._last_end:.1f} s ago: wait {wait:.1f} s")
        window = self.limits.duty_window_s
        used = sum(s.frames for s in self._history if s.end > now - window)
        if used + frames > self.limits.duty_fraction * window * FRAMES_PER_S + _EPS:
            raise Refusal(
                "duty_limit",
                f"that would send more than {self.limits.duty_fraction:.0%} of the last {window:g} s: wait and retry",
            )
        if sum(1 for s in self._history if s.start > now - 3600.0) >= self.limits.max_per_hour:
            raise Refusal(
                "duty_limit", f"{self.limits.max_per_hour} streams were sent in the last hour: wait and retry"
            )
        return call

    def _module_free(self, target: Target, now: float) -> bool:
        open_, heard = target.activity()
        return not open_ and (heard is None or now - heard >= self.limits.busy_quiet_s - _EPS)

    async def acquire(
        self, target: Target, *, frames: int, sid: int, callsign: str | None = None, send_id: str
    ) -> Permit:
        """``check``, then wait up to ``busy_wait_s`` for the module to be quiet and the link to be ready."""
        call = self.check(target, frames=frames, callsign=callsign)
        self._waiting = send_id
        self._wait_cancelled = False
        self._emit()
        try:
            deadline = self._clock() + self.limits.busy_wait_s
            while True:
                now = self._clock()
                if self._wait_cancelled:
                    raise WaitCancelled("stopped while waiting for the module: nothing was sent")
                self._require_armed(now)
                free = self._module_free(target, now)
                ready = target.endpoint() is not None
                if free and ready:
                    break
                if now >= deadline - _EPS:
                    if not free:
                        raise Refusal(
                            "module_busy",
                            f"module {target.module} has been busy for {self.limits.busy_wait_s:g} s: try again later",
                        )
                    raise Refusal(
                        "link_not_ready",
                        f"link {target.link_id} is not linked for sending: link it in talk mode, then send",
                    )
                await self._sleep(min(_POLL_S, max(deadline - now, 0.0)))
        finally:
            self._waiting = None
        endpoint = target.endpoint()
        peer = (str(endpoint[1][0]), int(endpoint[1][1])) if endpoint is not None else None
        permit = Permit(id=send_id, target=target, callsign=call, sid=sid & 0xFFFF, max_frames=frames, peer=peer)
        self._current = permit
        self._started = self._clock()
        self._emit()
        return permit

    # -- the stream write ---------------------------------------------------------------------------------------

    def transmit(self, permit: Permit, packet: StreamPacket | bytes) -> None:
        """Write one packet of the permit's stream, or raise ``Refusal`` and write nothing."""

        def refuse(why: str) -> Refusal:
            return Refusal(PACKET_REFUSED, f"packet refused: {why}")

        if isinstance(packet, bytes | bytearray | memoryview):
            data = bytes(packet)
            if data[:4] == PACKET_MAGIC:
                raise refuse("packet mode (M17P) is not sent in this version")
            if len(data) != STREAM_LEN or data[:4] != STREAM_MAGIC:
                raise refuse(f"not a {STREAM_LEN}-byte stream packet")
            try:
                packet = StreamPacket.parse(data)
            except PacketError as exc:
                raise refuse(str(exc)) from None
        if not isinstance(packet, StreamPacket):
            raise refuse("not a stream packet")
        if permit is not self._current or permit.released:
            raise refuse("the permit is not the current one")
        if permit.ended:
            raise refuse("the stream has already ended")
        if packet.sid != permit.sid:
            raise refuse(f"stream id {packet.sid:#06x} is not the permit's {permit.sid:#06x}")
        try:
            src_ok = packet.lsd.src == encode_callsign(permit.callsign)
        except AddressError:
            src_ok = False
        if not src_ok:
            raise refuse(f"SRC {packet.lsd.src_call!r} is not {permit.callsign!r}")
        if packet.frame_number != permit.sent:
            raise refuse(f"frame {packet.frame_number} out of order: expected {permit.sent}")
        if permit.sent >= permit.max_frames:
            raise refuse(f"the permit allows {permit.max_frames} frames")
        if permit.stopping and not packet.last:
            raise refuse("the stream is stopping: only the end frame may follow")
        endpoint = permit.target.endpoint()
        if endpoint is None:
            raise Refusal("link_not_ready", f"link {permit.target.link_id} is no longer linked for sending")
        data = packet.to_bytes()
        if len(data) != STREAM_LEN:
            raise refuse(f"not a {STREAM_LEN}-byte stream packet")
        transport, peer = endpoint
        self._write(transport, peer, data)
        permit.sent += 1
        if packet.last:
            permit.ended = True

    def _write(self, transport: Any, peer: tuple, data: bytes) -> None:
        # The one stream write in src (repo hard rule 3; tests/test_one_transmit_path.py holds it there).
        transport.sendto(data, peer)

    def release(self, permit: Permit) -> None:
        """End the permit: record its airtime and start the cool-down. Safe to call twice."""
        if permit.released:
            return
        permit.released = True
        if permit is self._current:
            now = self._clock()
            if permit.sent:
                self._history.append(_Sent(start=self._started or now, end=now, frames=permit.sent))
                self._last_end = now
            self._current = None
            self._started = None
        self.tick()
        self._emit()

    # -- arming ---------------------------------------------------------------------------------------------------

    def arm(self, minutes: float | None = None) -> dict:
        """Arm sending for ``minutes`` (default ``tx.arm_minutes``, 1-240). Needs a valid operator callsign."""
        self._callsign(None)
        span = float(self._setting("arm_minutes") if minutes is None else minutes)
        if not 1 <= span <= 240:
            raise ValueError("arm for 1 to 240 minutes")
        self._armed_until = self._clock() + span * 60.0
        self._armed_until_utc = _utc(time.time() + span * 60.0)
        self._emit()
        return self.state()

    def disarm(self) -> dict:
        """Disarm now; a stream being sent stops within one frame."""
        self._armed_until = None
        self._armed_until_utc = None
        if self._current is not None:
            self._current.stopping = True
        self._emit()
        return self.state()

    def stop(self) -> bool:
        """Ask the current stream to end within one frame, or cancel a send still waiting for the module (it then
        sends nothing). False when nothing is being sent or waiting."""
        if self._current is None and self._waiting is not None:
            self._wait_cancelled = True
            self._emit()
            return True
        if self._current is None or self._current.released or self._current.ended:
            return False
        self._current.stopping = True
        self._emit()
        return True

    def tick(self) -> None:
        """Apply arm expiry (deferred while a stream is being sent) and report a state that changed with time."""
        now = self._clock()
        if self._armed_until is not None and now >= self._armed_until and self._current is None:
            self._armed_until = None
            self._armed_until_utc = None
        self._history = [s for s in self._history if s.end > now - max(3600.0, self.limits.duty_window_s)]
        self._emit()

    # -- state ----------------------------------------------------------------------------------------------------

    def _state(self, now: float) -> TxState:
        if self._current is not None:
            return TxState.TRANSMITTING
        if self._armed_until is None or not self._is_armed(now):
            return TxState.DISARMED
        if self._waiting is not None:
            return TxState.WAITING_FOR_MODULE
        if self._last_end is not None and now - self._last_end < self.limits.spacing_s - _EPS:
            return TxState.COOLING_DOWN
        return TxState.ARMED

    def state(self) -> dict:
        now = self._clock()
        armed = self._armed_until is not None and (self._is_armed(now) or self._current is not None)
        current = None
        if self._current is not None:
            p = self._current
            current = {
                "id": p.id,
                "link_id": p.target.link_id,
                "module": p.target.module,
                "callsign": p.callsign,
                "sid": p.sid,
                "max_frames": p.max_frames,
                "sent": p.sent,
                "stopping": p.stopping,
            }
        try:
            callsign = self._callsign(None)
        except Refusal:
            callsign = None
        return {
            "state": str(self._state(now)),
            "armed": armed,
            "armed_until_utc": self._armed_until_utc if armed else None,
            "remaining_s": round(max(self._armed_until - now, 0.0), 1) if armed and self._armed_until else 0.0,
            "callsign": callsign,
            "current": current,
            "limits": {
                "arm_minutes": self._setting("arm_minutes"),
                "max_stream_s": self._setting("max_stream_s"),
                **asdict(self.limits),
            },
            "public_ok": list(self._setting("public_ok")),
        }

    def _emit(self) -> None:
        if self._on_change is None:
            return
        snapshot = self.state()
        key = (
            snapshot["state"],
            snapshot["armed"],
            snapshot["armed_until_utc"],
            None if snapshot["current"] is None else (snapshot["current"]["id"], snapshot["current"]["stopping"]),
        )
        if key != self._last_emitted:
            self._last_emitted = key
            self._on_change(snapshot)
