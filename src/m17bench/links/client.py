"""A reflector client link (Part II), listen-only unless sending is armed.

The link sends only ``LSTN``, ``CONN``, ``PONG`` and ``DISC``, all through ``ClientLink._send_control``. It has no way
to send a stream or packet-mode datagram. In talk mode (``set_talk(True)``, while the transmit guard is armed) it links
with ``CONN`` and lends its socket to the guard through ``_tx_endpoint()``; only ``tx/guard.py`` writes to it.
"""

from __future__ import annotations

import asyncio
import contextlib
import socket
import time
from collections.abc import Callable
from typing import Any

from m17bench.links.base import LinkState, LinkStatus, LinkTimers
from m17bench.protocol.address import ALPHABET, CLIENT_CALLSIGN_RE
from m17bench.protocol.packets import Control, build_conn, build_disc, build_lstn, build_pong, classify

DatagramHandler = Callable[[bytes, tuple[str, int], int, int], None]  # data, peer, t_mono_ns, t_utc_ns

# The only datagrams a client link may send, with their lengths.
_CONTROL_SENDS = {b"LSTN": 11, b"CONN": 11, b"PONG": 10, b"DISC": 10}

_LINK_CALL_BASE = 8
_DEFAULT_TIMERS = LinkTimers()  # frozen, so one shared default is safe


class CallsignError(ValueError):
    """A callsign a reflector would not accept."""


class ControlSendRefused(RuntimeError):
    """An attempt to send something other than a client control packet through a link."""


def link_callsign(operator: str, suffix: str = "B") -> str:
    """The link's callsign: ``operator`` padded to eight characters, then ``suffix`` (``"N0CALL"`` -> ``"N0CALL  B"``)."""
    call = operator.strip().upper()
    if not CLIENT_CALLSIGN_RE.fullmatch(call):
        raise CallsignError(f"{operator!r} is not a callsign a reflector accepts")
    if len(call) > _LINK_CALL_BASE:
        raise CallsignError(f"{operator!r} is longer than {_LINK_CALL_BASE} characters, leaving no room for a suffix")
    tail = suffix.upper()
    if len(tail) != 1 or tail == " " or tail not in ALPHABET:
        raise CallsignError(f"the link suffix is one M17 character, got {suffix!r}")
    result = call.ljust(_LINK_CALL_BASE) + tail
    if not CLIENT_CALLSIGN_RE.fullmatch(result):
        raise CallsignError(f"{result!r} is not a callsign a reflector accepts")
    return result


class _Protocol(asyncio.DatagramProtocol):
    def __init__(self, link: ClientLink) -> None:
        self._link = link

    def datagram_received(self, data: bytes, addr: tuple[Any, ...]) -> None:
        self._link._received(data, addr)

    def error_received(self, exc: Exception) -> None:  # ICMP errors: the dead timer handles a missing reflector
        pass


class ClientLink:
    """One client link to one reflector module, listen-only where the reflector allows it."""

    def __init__(
        self,
        *,
        id: str,
        host: str,
        port: int = 17000,
        module: str,
        callsign: str,
        lstn_fallback: bool = True,
        timers: LinkTimers = _DEFAULT_TIMERS,
        on_datagram: DatagramHandler,
        on_status: Callable[[LinkStatus], None] | None = None,
    ) -> None:
        if len(module) != 1 or not "A" <= module <= "Z":
            raise ValueError(f"a module is one letter A-Z, got {module!r}")
        self._id = id
        self._host = host
        self._port = port
        self._module = module
        self._callsign = callsign
        self._lstn_fallback = lstn_fallback
        self._timers = timers
        self._on_datagram = on_datagram
        self._on_status = on_status

        self._state = LinkState.IDLE
        self._mode: str | None = None
        self._designation: str | None = None
        self._relinks = 0
        self._last_rx_ns: int | None = None
        self._refused_reason: str | None = None
        self._fallback_reason: str | None = None
        self._lstn_ignored = False  # the reflector ignored LSTN and answered CONN: relink with CONN straight away
        self._wait_s = timers.retry_s  # the next wait between resends; doubles on silence, reset by an answer

        self._transport: asyncio.DatagramTransport | None = None
        self._peer: tuple[Any, ...] | None = None
        self._task: asyncio.Task[None] | None = None
        self._reply: asyncio.Future[str] | None = None
        self._disc_ack = asyncio.Event()
        self._kicked = asyncio.Event()
        self._poked = asyncio.Event()  # the wanted mode changed while linking: start the sequence again now
        self._talk = False  # talk mode wanted: link with CONN only
        self._retalk = False  # the watch ended for a mode change: DISC before relinking
        self.dropped = 0  # datagrams from anyone but the reflector

    # -- public -----------------------------------------------------------------------------------------------------

    async def start(self) -> None:
        """Begin linking in the background. Watch ``status()`` or ``on_status`` for ``LINKED``."""
        if self._task is not None:
            raise RuntimeError("link already started")
        self._task = asyncio.create_task(self._run(), name=f"link-{self._id}")

    async def stop(self) -> None:
        """Disconnect: ``DISC`` every ``disc_retry_s`` until acknowledged or ``disc_tries`` sent, then ``STOPPED``."""
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
        if self._transport is not None and self._state == LinkState.LINKED:
            await self._disc()
        self._close()
        self._update(state=LinkState.STOPPED)

    async def set_talk(self, talk: bool) -> None:
        """Link with ``CONN`` only (mode ``talk``) while ``talk``; otherwise ``LSTN`` with the fallback as configured.

        A linked link in the wrong mode sends ``DISC`` and relinks in the background; a ``conn-fallback`` link that
        becomes talk only changes its mode. Watch ``status()`` for the new mode.
        """
        if talk == self._talk:
            return
        self._talk = talk
        if self._state == LinkState.LINKED and talk and self._mode == "conn-fallback":
            self._update(mode="talk")
        elif self._state == LinkState.LINKED:
            self._retalk = True
            self._kicked.set()
        elif self._state in (LinkState.LINKING, LinkState.RELINKING):
            self._poked.set()
        elif self._state == LinkState.REFUSED and self._task is not None:
            self._task = asyncio.create_task(self._run(), name=f"link-{self._id}")

    def status(self) -> LinkStatus:
        return LinkStatus(
            id=self._id,
            state=self._state,
            mode=self._mode,
            host=self._host,
            port=self._port,
            module=self._module,
            callsign=self._callsign,
            designation=self._designation,
            relinks=self._relinks,
            last_packet_mono_ns=self._last_rx_ns,
            refused_reason=self._refused_reason,
            peer_address=str(self._peer[0]) if self._peer is not None else None,
            fallback_reason=self._fallback_reason,
        )

    # -- the link sequence ------------------------------------------------------------------------------------------

    async def _run(self) -> None:
        self._update(state=LinkState.LINKING)
        while True:
            await self._open()
            if not await self._link_sequence():
                self._close()
                self._update(state=LinkState.REFUSED)
                return
            if self._talk and self._mode == "conn-fallback":
                self._update(mode="talk")
            if self._mode_wanted():
                await self._watch()
            else:
                self._retalk = True
            if self._retalk:
                self._retalk = False
                await self._disc()
            else:
                self._relinks += 1
            self._close()
            self._update(state=LinkState.RELINKING, mode=None)

    async def _open(self) -> None:
        """Resolve the reflector and open one UDP socket; retry, backing off, while that fails."""
        loop = asyncio.get_running_loop()
        while True:
            try:
                infos = await loop.getaddrinfo(self._host, self._port, type=socket.SOCK_DGRAM)
                family, _, _, _, sockaddr = infos[0]
                local = ("::", 0) if family == socket.AF_INET6 else ("0.0.0.0", 0)
                transport, _ = await loop.create_datagram_endpoint(
                    lambda: _Protocol(self), local_addr=local, family=family
                )
            except OSError:
                await asyncio.sleep(self._backoff())
                continue
            self._peer = sockaddr
            self._transport = transport
            self._kicked.clear()
            return

    def _mode_wanted(self) -> bool:
        """Whether the linked mode matches what is wanted (talk asked for while an ``LSTN`` was in flight, say)."""
        return (self._mode == "talk") == self._talk

    async def _link_sequence(self) -> bool:
        """Link in the wanted mode; False when refused. Silence is never a refusal: the link keeps asking, backing off.

        Disarmed with ``lstn_fallback`` on, a reflector that ignores ``LSTN`` for ``silent_tries`` sends is asked with
        ``CONN``; if that goes unanswered too, the link alternates between the two until one is answered.
        """
        while True:
            self._poked.clear()
            if self._talk:
                answer = await self._request(build_conn(self._callsign, self._module))
                if answer == "poked":
                    continue
                if answer == "ACKN":
                    self._update(state=LinkState.LINKED, mode="talk", refused_reason=None)
                    return True
                self._refused_reason = f"the reflector refused module {self._module}"
                return False
            if not (self._lstn_fallback and self._lstn_ignored):
                tries = self._timers.silent_tries if self._lstn_fallback else None
                answer = await self._request(build_lstn(self._callsign, self._module), tries)
                if answer == "poked":
                    continue
                if answer == "ACKN":
                    self._lstn_ignored = False
                    self._update(state=LinkState.LINKED, mode="listen", refused_reason=None, fallback_reason=None)
                    return True
                if answer == "NACK" and not self._lstn_fallback:
                    self._refused_reason = f"the reflector refused a listen-only link to module {self._module}"
                    return False
                ignored = answer == "silent"
                reason = (
                    "the reflector did not answer a listen-only link request"
                    if ignored
                    else "the reflector refused a listen-only link"
                )
            else:
                ignored, reason = True, self._fallback_reason
            answer = await self._request(build_conn(self._callsign, self._module), self._timers.silent_tries)
            if answer == "poked":
                continue
            if answer == "ACKN":
                self._lstn_ignored = ignored
                self._update(state=LinkState.LINKED, mode="conn-fallback", refused_reason=None, fallback_reason=reason)
                return True
            if answer == "NACK":
                self._refused_reason = f"the reflector refused module {self._module}"
                return False
            self._lstn_ignored = False  # CONN unanswered too: the reflector may be down, so ask with LSTN again

    def _backoff(self) -> float:
        """The wait before the next resend, then double it for the one after, up to ``retry_max_s``."""
        wait = self._wait_s
        self._wait_s = min(wait * 2, self._timers.retry_max_s)
        return wait

    async def _request(self, packet: bytes, tries: int | None = None) -> str:
        """Send ``packet`` until answered, waiting longer after each silence; ``tries`` caps the sends.

        Returns ``"ACKN"`` or ``"NACK"``; ``"silent"`` after ``tries`` unanswered sends; ``"poked"`` when the wanted
        mode changed meanwhile. An answer resets the wait to ``retry_s``.
        """
        loop = asyncio.get_running_loop()
        reply: asyncio.Future[str] = loop.create_future()
        poked = asyncio.ensure_future(self._poked.wait())
        self._reply = reply
        sent = 0
        try:
            while tries is None or sent < tries:
                self._send_control(packet)
                sent += 1
                done, _ = await asyncio.wait(
                    {reply, poked}, timeout=self._backoff(), return_when=asyncio.FIRST_COMPLETED
                )
                if reply in done:
                    self._wait_s = self._timers.retry_s
                    return reply.result()
                if poked in done:
                    self._wait_s = self._timers.retry_s
                    return "poked"
            return "silent"
        finally:
            self._reply = None
            poked.cancel()

    async def _watch(self) -> None:
        """Keep the link alive with our own ``PONG``; return when it goes quiet for ``dead_s`` or the reflector drops us."""
        t = self._timers
        next_pong = time.monotonic() + t.pong_s
        while True:
            if self._kicked.is_set():
                return
            now = time.monotonic()
            last = (self._last_rx_ns or time.monotonic_ns()) / 1e9
            if now - last >= t.dead_s:
                return
            if now >= next_pong:
                self._send_control(build_pong(self._callsign))
                next_pong = now + t.pong_s
            wait = max(0.0, min(next_pong, last + t.dead_s) - now)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._kicked.wait(), wait)

    # -- receive ----------------------------------------------------------------------------------------------------

    def _received(self, data: bytes, addr: tuple[Any, ...]) -> None:
        t_mono = time.monotonic_ns()
        t_utc = time.time_ns()
        if self._peer is None or tuple(addr[:2]) != tuple(self._peer[:2]):
            self.dropped += 1
            return
        self._last_rx_ns = t_mono
        packet = classify(data)
        if not isinstance(packet, Control):
            self._on_datagram(bytes(data), (addr[0], addr[1]), t_mono, t_utc)
            return
        if packet.kind == "PING":
            if packet.callsign and packet.callsign != self._designation:
                self._update(designation=packet.callsign)
            self._send_control(build_pong(self._callsign))
        elif packet.kind in ("ACKN", "NACK"):
            if self._reply is not None and not self._reply.done():
                self._reply.set_result(packet.kind)
        elif packet.kind == "DISC_ACK":
            self._disc_ack.set()
        elif packet.kind == "DISC" and self._state == LinkState.LINKED:
            self._kicked.set()  # the reflector dropped us; no acknowledgement is due, so relink

    # -- send: the only path to the socket --------------------------------------------------------------------------

    def _send_control(self, data: bytes) -> None:
        """Send a client control packet. Refuses anything but ``LSTN``, ``CONN``, ``PONG`` and the 10-byte ``DISC``."""
        size = _CONTROL_SENDS.get(bytes(data[:4]))
        if size is None or len(data) != size:
            raise ControlSendRefused(f"a client link sends only LSTN, CONN, PONG and DISC, not {bytes(data[:4])!r}")
        if self._transport is not None and self._peer is not None:
            self._transport.sendto(data, self._peer)

    def _tx_endpoint(self) -> tuple[asyncio.DatagramTransport, tuple[Any, ...]] | None:
        """The socket and peer for the transmit guard: present only while ``LINKED`` in mode ``talk``.

        Private: only ``LinkRuntime.target()`` hands it to ``tx/guard.py``, the one transmit path.
        """
        if self._state != LinkState.LINKED or self._mode != "talk":
            return None
        if self._transport is None or self._peer is None:
            return None
        return self._transport, self._peer

    async def _disc(self) -> None:
        """``DISC`` every ``disc_retry_s`` until acknowledged or ``disc_tries`` sent."""
        self._disc_ack.clear()
        for _ in range(self._timers.disc_tries):
            self._send_control(build_disc(self._callsign))
            try:
                await asyncio.wait_for(self._disc_ack.wait(), self._timers.disc_retry_s)
                return
            except TimeoutError:
                continue

    # -- internals --------------------------------------------------------------------------------------------------

    def _close(self) -> None:
        if self._transport is not None:
            self._transport.close()
        self._transport = None

    def _update(self, **changes: Any) -> None:
        for name, value in changes.items():
            setattr(self, f"_{name}", value)
        if self._on_status is not None:
            self._on_status(self.status())
