"""A loopback fake reflector for tests, written from the Part II facts (our own code, no reflector source).

It listens on 127.0.0.1, port 0, answers CONN/LSTN, pings its clients and acknowledges DISC.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from typing import Any

from m17bench.protocol.packets import Control, build_ackn, build_disc_ack, build_nack, build_ping, classify

Peer = tuple[str, int]


class _Protocol(asyncio.DatagramProtocol):
    def __init__(self, fake: FakeReflector) -> None:
        self._fake = fake

    def datagram_received(self, data: bytes, addr: tuple[Any, ...]) -> None:
        self._fake._received(bytes(data), (addr[0], addr[1]))


class FakeReflector:
    """``ignore``: link requests (``LSTN``, ``CONN``) dropped without an answer. ``ack_disc_after``: acknowledge a client's DISC from its n-th try; 0 never acknowledges."""

    def __init__(
        self,
        *,
        designation: str = "M17-TST",
        modules: str = "ABCDEFGHIJKLMNOPQRSTUVWXYZ",
        accept_lstn: bool = True,
        ignore: tuple[str, ...] = (),
        ping_s: float = 3.0,
        ack_disc_after: int = 1,
    ) -> None:
        self.designation = designation
        self.modules = modules
        self.accept_lstn = accept_lstn
        self.ignore = ignore  # request kinds (LSTN, CONN) dropped without an answer
        self.ping_s = ping_s
        self.ack_disc_after = ack_disc_after
        self.received: list[tuple[bytes, Peer]] = []
        self.times: list[float] = []  # monotonic arrival time of each received datagram
        self.clients: dict[Peer, tuple[str, str, str]] = {}
        self.silent = False
        self.pings_sent = 0
        self._disc_tries: dict[Peer, int] = {}
        self._transport: asyncio.DatagramTransport | None = None
        self._pinger: asyncio.Task[None] | None = None

    async def start(self) -> tuple[str, int]:
        loop = asyncio.get_running_loop()
        self._transport, _ = await loop.create_datagram_endpoint(lambda: _Protocol(self), local_addr=("127.0.0.1", 0))
        self._pinger = asyncio.create_task(self._ping_loop())
        host, port = self._transport.get_extra_info("sockname")[:2]
        return host, port

    async def stop(self) -> None:
        if self._pinger is not None:
            self._pinger.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._pinger
        if self._transport is not None:
            self._transport.close()
        self._transport = None

    async def send_to_clients(self, module: str, datagrams: list[bytes], gap_s: float = 0.002) -> None:
        for data in datagrams:
            for peer, (_, _, mod) in list(self.clients.items()):
                if mod == module:
                    self._send(data, peer)
            await asyncio.sleep(gap_s)

    def count(self, magic: bytes) -> int:
        return sum(1 for data, _ in self.received if data[:4] == magic)

    def _send(self, data: bytes, peer: Peer) -> None:
        if self._transport is not None:
            self._transport.sendto(data, peer)

    async def _ping_loop(self) -> None:
        while True:
            await asyncio.sleep(self.ping_s)
            if self.silent:
                continue
            for peer in list(self.clients):
                self._send(build_ping(self.designation), peer)
                self.pings_sent += 1

    def _received(self, data: bytes, peer: Peer) -> None:
        self.received.append((data, peer))
        self.times.append(time.monotonic())
        if data[:4] == b"CONN" and len(data) == 37:
            self._send(build_nack(), peer)
            return
        packet = classify(data)
        if not isinstance(packet, Control):
            return
        if packet.kind in self.ignore:
            return
        if packet.kind in ("CONN", "LSTN"):
            ok = packet.module in self.modules and (packet.kind == "CONN" or self.accept_lstn)
            if ok:
                self.clients[peer] = (packet.kind, packet.callsign or "", packet.module or "")
                self._send(build_ackn(), peer)
            else:
                self._send(build_nack(), peer)
        elif packet.kind == "DISC":
            tries = self._disc_tries.get(peer, 0) + 1
            self._disc_tries[peer] = tries
            if self.ack_disc_after and tries >= self.ack_disc_after:
                self.clients.pop(peer, None)
                self._send(build_disc_ack(), peer)
