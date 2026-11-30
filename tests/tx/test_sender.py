"""The sender: packets built, paced and recorded, through a real guard to a fake transport on a fake clock.

No sockets: the target's endpoint is a transport that records ``sendto`` with the clock reading at the time.
"""

from __future__ import annotations

import asyncio
import itertools
from pathlib import Path

import pytest

from m17bench.protocol.address import encode_callsign
from m17bench.protocol.lsd import VOICE_3200, Lsd, MetaTextCollector, encode_meta_text
from m17bench.protocol.packets import StreamPacket
from m17bench.store.recordings import RecordingStore
from m17bench.streams.assembler import Arrival, Received, Stream
from m17bench.tx import Guard, Sender, Target, TxLimits
from m17bench.tx.sender import reflector_dst

CALL = "N0CALL"
PEER = ("127.0.0.1", 17000)


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0
        self.on_sleep = None

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.now += seconds
        if self.on_sleep is not None:
            self.on_sleep()


class FakeTransport:
    def __init__(self, clock: Clock) -> None:
        self.clock = clock
        self.sent: list[tuple[bytes, tuple, float]] = []

    def sendto(self, data: bytes, peer: tuple) -> None:
        self.sent.append((data, peer, self.clock.now))

    def packets(self) -> list[StreamPacket]:
        return [StreamPacket.parse(d) for d, _, _ in self.sent]


class Bench:
    def __init__(self, tmp_path: Path) -> None:
        self.clock = Clock()
        self.transport = FakeTransport(self.clock)
        self.events: list[dict] = []
        self.store = RecordingStore(tmp_path / "data")
        self.designation: str | None = "M17-TST"
        self.guard = Guard(
            {"arm_minutes": 30, "max_stream_s": 30, "public_ok": []},
            operator=lambda: CALL,
            limits=TxLimits(),
            clock=self.clock,
            sleep=self.clock.sleep,
        )
        self.guard.arm()
        self.sender = Sender(
            self.guard,
            self.store,
            self,
            clock=self.clock,
            sleep=self.clock.sleep,
            utc_ns=lambda: 1_790_000_000_000_000_000 + int(self.clock.now * 1e9),
        )

    def publish(self, event: dict) -> dict:
        self.events.append(event)
        return event

    def target(self) -> Target:
        return Target(
            link_id="lab-t",
            module="T",
            host="127.0.0.1",
            address="127.0.0.1",
            endpoint=lambda: (self.transport, PEER),
            activity=lambda: (False, None),
            designation=lambda: self.designation,
        )

    def send(self, payloads: list[bytes], **kw) -> dict:
        return asyncio.run(self.sender.send(payloads, self.target(), send_id=kw.pop("send_id", "s1"), **kw))


def payloads(n: int, seed: int = 0) -> list[bytes]:
    return [bytes([(seed + i) & 0xFF]) * 16 for i in range(n)]


@pytest.fixture
def bench(tmp_path: Path) -> Bench:
    return Bench(tmp_path)


def test_n_payloads_make_n_packets(bench: Bench) -> None:
    result = bench.send(payloads(10))
    got = bench.transport.packets()
    assert len(got) == 10
    assert [p.frame_number for p in got] == list(range(10))
    assert [p.last for p in got] == [False] * 9 + [True]
    assert all(p.crc_ok for p in got)
    assert len({p.sid for p in got}) == 1
    for p, payload in zip(got, payloads(10), strict=True):
        assert p.lsd.src == encode_callsign(CALL)
        assert p.lsd.dst_call == "M17-TST T"
        assert p.lsd.type == VOICE_3200
        assert p.lsd.meta == bytes(14)
        assert p.payload == payload
    assert {peer for _, peer, _ in bench.transport.sent} == {PEER}
    assert result["outcome"] == "done" and result["frames"] == 10 and result["src"] == CALL
    assert result["dst"] == "M17-TST T" and result["sid"] == f"{got[0].sid:04x}"


def test_dst_is_left_justified_to_eight() -> None:
    assert reflector_dst("M17-TST", "T") == "M17-TST T"
    assert reflector_dst("URFTST", "B") == "URFTST  B"


def test_dst_given_and_broadcast(bench: Bench) -> None:
    bench.designation = None
    bench.send(payloads(2), dst="AB1CD")
    assert bench.transport.packets()[0].lsd.dst_call == "AB1CD"
    bench.clock.now += 10
    bench.send(payloads(2), dst="BROADCAST", send_id="s2")
    assert bench.transport.packets()[-1].lsd.dst_call == "BROADCAST"


def test_no_designation_and_no_dst_is_link_not_ready(bench: Bench) -> None:
    bench.designation = None
    result = bench.send(payloads(3))
    assert result["outcome"] == "refused" and result["refusal"] == "link_not_ready"
    assert bench.transport.sent == [] and result["recording"] is None
    assert bench.guard.state()["current"] is None


def test_packets_leave_on_40_ms_deadlines(bench: Bench) -> None:
    bench.send(payloads(25))
    times = [t for _, _, t in bench.transport.sent]
    assert [round(t - times[0], 6) for t in times] == [round(k * 0.04, 6) for k in range(25)]


def test_deadlines_are_absolute(bench: Bench) -> None:
    async def slow_sleep(seconds: float) -> None:
        bench.clock.now += seconds + 0.01  # every sleep overshoots by 10 ms

    bench.sender._sleep = slow_sleep
    bench.send(payloads(10))
    times = [t for _, _, t in bench.transport.sent]
    assert max(t - (times[0] + k * 0.04) for k, t in enumerate(times)) <= 0.0100001


def test_stop_after_three_packets_sends_a_fourth_with_the_end_bit(bench: Bench) -> None:
    def stop_after_three() -> None:
        if len(bench.transport.sent) == 3:
            bench.guard.stop()

    bench.clock.on_sleep = stop_after_three
    result = bench.send(payloads(20))
    got = bench.transport.packets()
    assert len(got) == 4 and [p.last for p in got] == [False, False, False, True]
    assert result["outcome"] == "stopped" and result["frames"] == 4
    assert bench.guard.state()["current"] is None


def test_meta_text_changes_only_on_superframes(bench: Bench) -> None:
    text = "A test from AB1CD on module T, okay"
    bench.send(payloads(40), meta_text=text)
    got = bench.transport.packets()
    blocks = encode_meta_text(text)
    assert len(blocks) == 3
    for p in got:
        assert p.lsd.meta == blocks[(p.frame_number // 6) % 3]
    changes = [p.frame_number for prev, p in itertools.pairwise(got) if p.lsd != prev.lsd]
    assert changes and all(fn % 6 == 0 for fn in changes)
    collector = MetaTextCollector()
    for p in got:
        collector.feed(p.lsd.meta)
    assert collector.complete and collector.text == text


def test_meta_bytes_as_given(bench: Bench) -> None:
    meta = bytes(range(14))
    bench.send(payloads(3), meta=meta)
    assert {p.lsd.meta for p in bench.transport.packets()} == {meta}
    with pytest.raises(ValueError):
        bench.send(payloads(3), meta=meta, meta_text="X")


def test_a_meta_list_moves_one_block_per_superframe_and_holds_the_last(bench: Bench) -> None:
    blocks = [bytes([n]) * 14 for n in (1, 2, 3)]
    bench.send(payloads(26), meta=blocks)
    sent = bench.transport.packets()
    assert len(sent) == 26
    for p in sent:
        assert p.lsd.meta == blocks[min(p.frame_number // 6, 2)]
    changes = [p.frame_number for prev, p in itertools.pairwise(sent) if p.lsd.meta != prev.lsd.meta]
    assert changes == [6, 12] and all(fn % 6 == 0 for fn in changes)
    for bad in ([], [bytes(13)], [bytes(14), "x"]):
        with pytest.raises(ValueError):
            bench.send(payloads(3), meta=bad)


def test_what_was_sent_is_recorded(bench: Bench) -> None:
    result = bench.send(payloads(12), send_id="send-a")
    rec = bench.store.get(result["recording"])
    assert rec.card["self"] is True and rec.card["sent_by"] == "send-a"
    assert rec.report["sent_by"] == "send-a" and rec.report["self"] is True
    assert rec.card["link"] == "lab-t" and rec.card["module"] == "T" and rec.card["frames"] == 12
    assert rec.report["ended_by"] == "end_bit" and rec.report["verdict"]["whole"] is True
    assert rec.report["timing"]["interarrival_ms"]["p50"] == 40.0
    assert [e["type"] for e in bench.events] == ["recording_changed"]
    assert bench.events[0]["id"] == rec.id


def _stream(sid: int, data: list[bytes]) -> Stream:
    lsd = Lsd(dst=encode_callsign("M17-TST T"), src=encode_callsign("AB1CD"), type=VOICE_3200)
    packets = []
    for i, payload in enumerate(data):
        p = StreamPacket.build(sid, lsd, i, payload)
        packets.append(Received(Arrival(p.to_bytes(), PEER, i * 40_000_000, i * 40_000_000), p))
    return Stream("lab-t", PEER, sid, packets, "end_bit")


def test_is_ours_by_sid_and_by_payload_hash(bench: Bench) -> None:
    sent = payloads(12, seed=7)
    result = bench.send(sent)
    sid = int(result["sid"], 16)
    other_sid = (sid + 1) & 0xFFFF or 1
    assert bench.sender.is_ours(_stream(sid, payloads(12, seed=99)))
    assert bench.sender.is_ours(_stream(other_sid, sent))  # re-SID'd copy
    assert not bench.sender.is_ours(_stream(other_sid, payloads(12, seed=99)))
    bench.clock.now += 601
    assert not bench.sender.is_ours(_stream(sid, sent))


def test_a_send_remembered_at_accept_is_ours_before_its_permit(bench: Bench) -> None:
    accepted = payloads(12, seed=5)
    bench.sender.remember(accepted)
    assert bench.sender.is_ours(_stream(0x1234, accepted))
    assert not bench.sender.is_ours(_stream(0x1234, payloads(12, seed=6)))
    bench.clock.now += 601
    assert not bench.sender.is_ours(_stream(0x1234, accepted))
