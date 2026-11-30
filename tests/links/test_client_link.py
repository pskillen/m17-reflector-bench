"""ClientLink against the loopback fake reflector. Timers are scaled down; everything stays on 127.0.0.1."""

from __future__ import annotations

import asyncio
import itertools
import socket
from collections.abc import Callable
from typing import Self

import pytest
from loopback.fake_reflector import FakeReflector

from m17bench.links import (
    CallsignError,
    ClientLink,
    ControlSendRefused,
    LinkState,
    LinkStatus,
    LinkTimers,
    link_callsign,
)
from m17bench.protocol.address import encode_callsign
from m17bench.protocol.lsd import VOICE_3200, Lsd
from m17bench.protocol.packets import PacketModePacket, StreamPacket, build_conn, build_disc, build_lstn, build_pong

CALL = link_callsign("N0CALL")
FAST = LinkTimers(retry_s=0.1, pong_s=5.0, dead_s=5.0, disc_retry_s=0.05, disc_tries=3)
LSD = Lsd(dst=0xFFFFFFFFFFFF, src=encode_callsign("AB1CD"), type=VOICE_3200, meta=bytes(14))

Factory = Callable[..., FakeReflector]


def stream_datagram(fn: int = 0) -> bytes:
    return StreamPacket.build(0x1234, LSD, fn, bytes(16)).to_bytes()


async def wait_until(predicate: Callable[[], bool], timeout: float = 3.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError("condition not met in time")
        await asyncio.sleep(0.01)


class Session:
    """A fake reflector and one link to it, with everything the link reported."""

    def __init__(self, fake: FakeReflector, **link_kwargs: object) -> None:
        self.fake = fake
        self.statuses: list[LinkStatus] = []
        self.datagrams: list[tuple[bytes, tuple[str, int], int, int]] = []
        self.link_kwargs = link_kwargs
        self.link: ClientLink

    async def __aenter__(self) -> Self:
        host, port = await self.fake.start()
        kwargs: dict[str, object] = {"module": "A", "timers": FAST, **self.link_kwargs}
        self.link = ClientLink(
            id="t1",
            host=host,
            port=port,
            callsign=CALL,
            on_datagram=lambda *a: self.datagrams.append(a),
            on_status=self.statuses.append,
            **kwargs,  # type: ignore[arg-type]
        )
        await self.link.start()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.link.stop()
        await self.fake.stop()

    @property
    def state(self) -> LinkState:
        return self.link.status().state

    async def linked(self) -> None:
        await wait_until(lambda: self.state == LinkState.LINKED)


def test_links_listen_only_and_reads_designation(fake_reflector: Factory) -> None:
    async def body() -> None:
        async with Session(fake_reflector(ping_s=0.05, designation="M17-TST")) as s:
            await s.linked()
            assert s.link.status().mode == "listen"
            await wait_until(lambda: s.link.status().designation == "M17-TST")
            kind, callsign, module = next(iter(s.fake.clients.values()))
            assert (kind, callsign, module) == ("LSTN", "N0CALL  B", "A")
            assert s.link.status().last_packet_mono_ns is not None
        assert s.state == LinkState.STOPPED
        assert [st.state for st in s.statuses][:2] == [LinkState.LINKING, LinkState.LINKED]

    asyncio.run(body())


def test_falls_back_to_conn_when_listen_only_is_refused(fake_reflector: Factory) -> None:
    async def body() -> None:
        async with Session(fake_reflector(accept_lstn=False)) as s:
            await s.linked()
            assert s.link.status().mode == "conn-fallback"
            assert s.fake.count(b"LSTN") >= 1 and s.fake.count(b"CONN") >= 1

    asyncio.run(body())


def test_falls_back_to_conn_when_listen_only_is_ignored(fake_reflector: Factory) -> None:
    async def body() -> None:
        async with Session(fake_reflector(ignore=("LSTN",))) as s:
            await s.linked()
            status = s.link.status()
            assert status.mode == "conn-fallback"
            assert status.fallback_reason == "the reflector did not answer a listen-only link request"
            assert s.fake.count(b"LSTN") == FAST.silent_tries and s.fake.count(b"CONN") == 1

    asyncio.run(body())


def test_relinks_with_conn_straight_away_once_listen_only_was_ignored(fake_reflector: Factory) -> None:
    async def body() -> None:
        timers = LinkTimers(retry_s=0.05, pong_s=5.0, dead_s=0.3, disc_retry_s=0.05, disc_tries=3)
        async with Session(fake_reflector(ignore=("LSTN",), ping_s=0.05), timers=timers) as s:
            await s.linked()
            lstns = s.fake.count(b"LSTN")
            s.fake.silent = True  # stop pinging: the link goes dead and relinks
            await wait_until(lambda: s.link.status().relinks == 1)
            s.fake.silent = False
            await s.linked()
            assert s.link.status().mode == "conn-fallback"
            assert s.fake.count(b"LSTN") == lstns and s.fake.count(b"CONN") >= 2

    asyncio.run(body())


def test_without_fallback_an_ignored_listen_link_keeps_asking_with_lstn_only(fake_reflector: Factory) -> None:
    async def body() -> None:
        async with Session(fake_reflector(ignore=("LSTN",)), lstn_fallback=False) as s:
            await wait_until(lambda: s.fake.count(b"LSTN") > FAST.silent_tries, timeout=5.0)
            assert s.state == LinkState.LINKING and s.fake.count(b"CONN") == 0

    asyncio.run(body())


def test_unanswered_requests_back_off_up_to_the_cap(fake_reflector: Factory) -> None:
    async def body() -> None:
        timers = LinkTimers(retry_s=0.05, retry_max_s=0.2, pong_s=5.0, dead_s=5.0, disc_retry_s=0.05, disc_tries=3)
        async with Session(fake_reflector(ignore=("LSTN", "CONN")), timers=timers) as s:
            await wait_until(lambda: len(s.fake.received) >= 8, timeout=5.0)
            loop_times = s.fake.times[:8]
            gaps = [b - a for a, b in itertools.pairwise(loop_times)]
            # 0.05, 0.1, 0.2, then capped at 0.2; without backoff all eight would arrive within 0.4 s
            assert gaps[0] < gaps[1] < gaps[2]
            assert all(g < 0.35 for g in gaps)
            assert loop_times[-1] - loop_times[0] > 1.0
            # alternating: three LSTNs, three CONNs, then LSTN again
            kinds = [data[:4] for data, _ in s.fake.received[:7]]
            assert kinds == [b"LSTN"] * 3 + [b"CONN"] * 3 + [b"LSTN"]
            assert s.state == LinkState.LINKING

    asyncio.run(body())


def test_an_answer_resets_the_backoff(fake_reflector: Factory) -> None:
    async def body() -> None:
        timers = LinkTimers(retry_s=0.05, retry_max_s=10.0, pong_s=5.0, dead_s=5.0, disc_retry_s=0.05, disc_tries=3)
        async with Session(fake_reflector(ignore=("LSTN",)), timers=timers) as s:
            await s.linked()  # three silent LSTNs grew the wait; the CONN answer resets it
            assert s.link._wait_s == timers.retry_s

    asyncio.run(body())


def test_arming_while_backing_off_asks_with_conn_at_once(fake_reflector: Factory) -> None:
    async def body() -> None:
        timers = LinkTimers(retry_s=5.0, pong_s=5.0, dead_s=5.0, disc_retry_s=0.05, disc_tries=3)
        async with Session(fake_reflector(ignore=("LSTN",)), timers=timers) as s:
            await wait_until(lambda: s.fake.count(b"LSTN") == 1)
            await s.link.set_talk(True)  # the next LSTN is 5 s away; the mode change must not wait for it
            await wait_until(lambda: s.state == LinkState.LINKED, timeout=1.0)
            assert s.link.status().mode == "talk"

    asyncio.run(body())


def test_without_fallback_a_refused_listen_link_is_refused(fake_reflector: Factory) -> None:
    async def body() -> None:
        async with Session(fake_reflector(accept_lstn=False), lstn_fallback=False) as s:
            await wait_until(lambda: s.state == LinkState.REFUSED)
            assert s.link.status().refused_reason == "the reflector refused a listen-only link to module A"
            assert s.fake.count(b"CONN") == 0

    asyncio.run(body())


def test_unknown_module_is_refused_with_the_reason(fake_reflector: Factory) -> None:
    async def body() -> None:
        async with Session(fake_reflector(modules="ABC"), module="T") as s:
            await wait_until(lambda: s.state == LinkState.REFUSED)
            assert s.link.status().refused_reason == "the reflector refused module T"
            assert s.link.status().mode is None

    asyncio.run(body())


def test_answers_every_ping_with_pong(fake_reflector: Factory) -> None:
    async def body() -> None:
        async with Session(fake_reflector(ping_s=0.03)) as s:
            await s.linked()
            await wait_until(lambda: s.fake.pings_sent >= 5)
            s.fake.silent = True
            await asyncio.sleep(0.1)
            assert s.fake.count(b"PONG") == s.fake.pings_sent

    asyncio.run(body())


def test_sends_its_own_pong_without_pings(fake_reflector: Factory) -> None:
    async def body() -> None:
        fake = fake_reflector(ping_s=60.0)
        timers = LinkTimers(retry_s=0.1, pong_s=0.05, dead_s=5.0, disc_retry_s=0.05, disc_tries=3)
        async with Session(fake, timers=timers) as s:
            await s.linked()
            await wait_until(lambda: s.fake.count(b"PONG") >= 3)
            assert s.fake.pings_sent == 0

    asyncio.run(body())


def test_relinks_after_silence(fake_reflector: Factory) -> None:
    async def body() -> None:
        timers = LinkTimers(retry_s=0.1, pong_s=5.0, dead_s=0.3, disc_retry_s=0.05, disc_tries=3)
        async with Session(fake_reflector(ping_s=0.05), timers=timers) as s:
            await s.linked()
            s.fake.silent = True
            await wait_until(lambda: s.link.status().relinks == 1)
            s.fake.silent = False
            await s.linked()
            assert s.link.status().relinks == 1
            assert LinkState.RELINKING in [st.state for st in s.statuses]
            assert s.fake.count(b"LSTN") >= 2

    asyncio.run(body())


def test_stop_retries_disc_until_acknowledged(fake_reflector: Factory) -> None:
    async def body() -> None:
        fake = fake_reflector(ack_disc_after=3)
        timers = LinkTimers(retry_s=0.1, pong_s=5.0, dead_s=5.0, disc_retry_s=0.05, disc_tries=5)
        async with Session(fake, timers=timers) as s:
            await s.linked()
        assert s.state == LinkState.STOPPED
        assert s.fake.count(b"DISC") == 3
        assert all(len(d) == 10 for d, _ in s.fake.received if d[:4] == b"DISC")
        assert s.fake.clients == {}

    asyncio.run(body())


def test_stop_gives_up_after_disc_tries(fake_reflector: Factory) -> None:
    async def body() -> None:
        async with Session(fake_reflector(ack_disc_after=0)) as s:
            await s.linked()
        assert s.state == LinkState.STOPPED
        assert s.fake.count(b"DISC") == FAST.disc_tries

    asyncio.run(body())


def test_stream_from_the_reflector_is_delivered_and_others_are_dropped(fake_reflector: Factory) -> None:
    async def body() -> None:
        async with Session(fake_reflector()) as s:
            await s.linked()
            await s.fake.send_to_clients("A", [stream_datagram(0), stream_datagram(1)])
            await wait_until(lambda: len(s.datagrams) == 2)
            data, peer, t_mono, t_utc = s.datagrams[0]
            assert data == stream_datagram(0)
            assert peer[1] == s.link.status().port
            assert t_mono > 0 and t_utc > 0

            link_addr = next(iter(s.fake.clients))
            stranger = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                stranger.bind(("127.0.0.1", 0))
                stranger.sendto(stream_datagram(2), link_addr)
                await wait_until(lambda: s.link.dropped == 1)
            finally:
                stranger.close()
            assert len(s.datagrams) == 2

    asyncio.run(body())


def test_never_transmits(fake_reflector: Factory) -> None:
    async def body() -> None:
        timers = LinkTimers(retry_s=0.1, pong_s=0.05, dead_s=0.3, disc_retry_s=0.05, disc_tries=3)
        async with Session(fake_reflector(ping_s=0.05, accept_lstn=False), timers=timers) as s:
            await s.linked()
            await s.fake.send_to_clients("A", [stream_datagram(fn) for fn in range(5)])
            s.fake.silent = True
            await wait_until(lambda: s.link.status().relinks >= 1)
            s.fake.silent = False
            await s.linked()
        magics = {d[:4] for d, _ in s.fake.received}
        assert magics <= {b"LSTN", b"CONN", b"PONG", b"DISC"}
        assert {b"LSTN", b"CONN", b"PONG", b"DISC"} <= magics

    asyncio.run(body())


@pytest.mark.parametrize(
    "data",
    [
        stream_datagram(0),
        PacketModePacket(lsf=bytes(30), payload=bytes(4)).to_bytes(),
        b"PING" + bytes(6),
        b"ACKN",
        b"DISC",  # the 4-byte acknowledgement is the reflector's to send
        build_lstn(CALL, "A") + b"x",
    ],
)
def test_control_send_refuses_everything_else(data: bytes) -> None:
    link = ClientLink(id="t", host="127.0.0.1", module="A", callsign=CALL, on_datagram=lambda *a: None)
    with pytest.raises(ControlSendRefused):
        link._send_control(data)


def test_control_send_allows_the_client_packets() -> None:
    link = ClientLink(id="t", host="127.0.0.1", module="A", callsign=CALL, on_datagram=lambda *a: None)
    for data in (build_lstn(CALL, "A"), build_conn(CALL, "A"), build_pong(CALL), build_disc(CALL)):
        link._send_control(data)  # no socket yet: accepted and dropped


def test_link_has_no_public_send() -> None:
    public = {name for name in dir(ClientLink) if not name.startswith("_")}
    assert public == {"start", "stop", "status", "set_talk"}


def test_talk_links_with_conn_and_back_to_listen(fake_reflector: Factory) -> None:
    async def body() -> None:
        async with Session(fake_reflector()) as s:
            await s.linked()
            assert s.link.status().mode == "listen" and s.link._tx_endpoint() is None
            assert s.link.status().peer_address == "127.0.0.1"
            await s.link.set_talk(True)
            await wait_until(lambda: s.state == LinkState.LINKED and s.link.status().mode == "talk")
            assert s.fake.count(b"CONN") == 1 and s.fake.count(b"DISC") == 1
            assert next(iter(s.fake.clients.values()))[0] == "CONN"
            endpoint = s.link._tx_endpoint()
            assert endpoint is not None and tuple(endpoint[1][:2]) == (s.link.status().host, s.link.status().port)
            lstn_before = s.fake.count(b"LSTN")
            await s.link.set_talk(False)
            await wait_until(lambda: s.state == LinkState.LINKED and s.link.status().mode == "listen")
            assert s.fake.count(b"DISC") == 2 and s.fake.count(b"LSTN") == lstn_before + 1
            assert s.link._tx_endpoint() is None
            assert s.link.status().relinks == 0
        magics = {d[:4] for d, _ in s.fake.received}
        assert magics <= {b"LSTN", b"CONN", b"PONG", b"DISC"}

    asyncio.run(body())


def test_conn_fallback_becoming_talk_only_changes_mode(fake_reflector: Factory) -> None:
    async def body() -> None:
        async with Session(fake_reflector(accept_lstn=False)) as s:
            await s.linked()
            assert s.link.status().mode == "conn-fallback" and s.link._tx_endpoint() is None
            conns = s.fake.count(b"CONN")
            await s.link.set_talk(True)
            assert s.link.status().mode == "talk" and s.link._tx_endpoint() is not None
            assert s.fake.count(b"CONN") == conns and s.fake.count(b"DISC") == 0

    asyncio.run(body())


def test_without_fallback_and_not_talking_no_conn_is_sent(fake_reflector: Factory) -> None:
    async def body() -> None:
        async with Session(fake_reflector(accept_lstn=False), lstn_fallback=False) as s:
            await wait_until(lambda: s.state == LinkState.REFUSED)
            await s.link.set_talk(False)  # unchanged: nothing happens
            await asyncio.sleep(0.15)
            assert s.state == LinkState.REFUSED and s.fake.count(b"CONN") == 0
            await s.link.set_talk(True)  # armed: a refused link tries again, with CONN
            await wait_until(lambda: s.link.status().mode == "talk")
            await s.link.set_talk(False)
            await wait_until(lambda: s.state == LinkState.REFUSED)
            assert s.link._tx_endpoint() is None

    asyncio.run(body())


def test_timer_defaults() -> None:
    t = LinkTimers()
    assert (t.retry_s, t.pong_s, t.dead_s, t.disc_retry_s, t.disc_tries) == (5.0, 10.0, 30.0, 1.0, 5)
    assert (t.retry_max_s, t.silent_tries) == (300.0, 3)


def test_link_callsign() -> None:
    assert link_callsign("N0CALL") == "N0CALL  B"
    assert link_callsign("ab1cd", "c") == "AB1CD   C"
    for bad in ("TEST", "N0CALLXYZ", ""):
        with pytest.raises(CallsignError):
            link_callsign(bad)
    with pytest.raises(CallsignError):
        link_callsign("N0CALL", "BB")
