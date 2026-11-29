from _streams_helpers import MS, PEER, arrival, packet

from m17bench.streams.assembler import Assembler


def feed(asm: Assembler, p, t_ms, peer=PEER):
    return asm.feed(arrival(p, t_ms, peer), p)


def test_opens_on_first_packet():
    asm = Assembler("m17-m17")
    out = feed(asm, packet(0), 0)
    assert out.opened is not None and out.opened.sid == 0xAC2B and out.closed == []
    assert feed(asm, packet(1), 40).opened is None
    assert len(asm.active()) == 1


def test_end_bit_then_grace_then_close():
    asm = Assembler("m17-m17")
    feed(asm, packet(0), 0)
    feed(asm, packet(1 | 0x8000), 40)
    out = feed(asm, packet(0x8000), 45)  # trailer inside the grace joins the stream
    assert out.closed == []
    assert asm.tick(40 * MS + 300 * MS) == []  # exactly at the grace: still open
    closed = asm.tick(40 * MS + 301 * MS)
    assert [s.ended_by for s in closed] == ["end_bit"]
    assert len(closed[0].packets) == 3
    assert asm.active() == []


def test_end_grace_closes_on_next_feed():
    asm = Assembler("m17-m17")
    feed(asm, packet(0 | 0x8000), 0)
    out = feed(asm, packet(0, sid=0x1111), 500, peer=("192.0.2.9", 17000))
    assert [s.ended_by for s in out.closed] == ["end_bit"]
    assert out.opened is not None and out.opened.sid == 0x1111


def test_timeout_close():
    asm = Assembler("m17-m17", stream_timeout_s=2.0)
    feed(asm, packet(0), 0)
    feed(asm, packet(1), 40)
    assert asm.tick(2040 * MS) == []
    closed = asm.tick(2041 * MS)
    assert [s.ended_by for s in closed] == ["timeout"]


def test_new_sid_closes_old():
    asm = Assembler("m17-m17")
    feed(asm, packet(0), 0)
    feed(asm, packet(1), 40)
    out = feed(asm, packet(0, sid=0x2222), 80)
    assert [(s.sid, s.ended_by) for s in out.closed] == [(0xAC2B, "new_sid")]
    assert out.opened.sid == 0x2222


def test_two_peers_same_sid_stay_apart():
    asm = Assembler("m17-m17")
    other = ("198.51.100.7", 17000)
    a = feed(asm, packet(0), 0)
    b = feed(asm, packet(0), 1, peer=other)
    feed(asm, packet(1), 40)
    feed(asm, packet(1), 41, peer=other)
    assert a.opened is not b.opened
    assert sorted(len(s.packets) for s in asm.active()) == [2, 2]
    assert {s.peer for s in asm.active()} == {PEER, other}


def test_flush_stops_open_streams():
    asm = Assembler("m17-m17")
    feed(asm, packet(0), 0)
    feed(asm, packet(0, sid=0x3333), 0, peer=("198.51.100.7", 17000))
    feed(asm, packet(0x8000, sid=0x3333), 40, peer=("198.51.100.7", 17000))
    assert sorted(s.ended_by for s in asm.flush()) == ["end_bit", "stopped"]
    assert asm.active() == []


def test_first_last_arrival():
    asm = Assembler("m17-m17")
    feed(asm, packet(0), 0)
    feed(asm, packet(1), 40)
    (stream,) = asm.active()
    assert stream.first_arrival.t_mono_ns == 0 and stream.last_arrival.t_mono_ns == 40 * MS
