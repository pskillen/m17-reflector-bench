from _streams_helpers import LSD, SIGNED_LSD, clean, corrupt, make_stream, packet, payload

from m17bench.protocol.lsd import Lsd
from m17bench.streams.analysis import classify_packets, codec_frames


def classes(items):
    return [pc.cls for pc in classify_packets(make_stream(items))]


def test_clean_stream_with_trailer():
    result = classes(clean(78))
    assert result == ["ok"] * 78 + ["trailer"]


def test_gap_records_missing():
    items = [(packet(0), 0), (packet(1), 40), (packet(4), 160), (packet(5 | 0x8000), 200)]
    pcs = classify_packets(make_stream(items))
    assert [pc.cls for pc in pcs] == ["ok", "ok", "gap", "ok"]
    assert pcs[2].missing == (2, 3)


def test_repeat_and_conflict():
    items = [(packet(0), 0), (packet(1), 40), (packet(1), 42), (packet(1, data=payload(1, salt=9)), 44)]
    assert classes(items) == ["ok", "ok", "repeat", "conflict"]


def test_late_out_of_order():
    items = [(packet(0), 0), (packet(2), 80), (packet(1), 90), (packet(3), 120)]
    assert classes(items) == ["ok", "gap", "late", "ok"]


def test_crc_fail():
    items = [(packet(0), 0), (corrupt(packet(1)), 40), (packet(2), 80)]
    assert classes(items) == ["ok", "crc_fail", "gap"]


def test_wrap_across_7fff():
    items = [(packet(0x7FFE), 0), (packet(0x7FFF), 40), (packet(0), 80), (packet(1 | 0x8000), 120)]
    pcs = classify_packets(make_stream(items))
    assert [pc.cls for pc in pcs] == ["ok", "ok", "wrap", "ok"]
    assert [pc.slot for pc in pcs] == [0x7FFE, 0x7FFF, 0x8000, 0x8001]


def test_signed_tail():
    items = [(packet(i, lsd=SIGNED_LSD), i * 40) for i in range(3)]
    items += [
        (packet(fn, lsd=SIGNED_LSD), 120 + k * 40) for k, fn in enumerate((0x7FFB, 0x7FFC, 0x7FFD, 0x7FFE, 0xFFFF))
    ]
    pcs = classify_packets(make_stream(items))
    assert [pc.cls for pc in pcs] == ["ok"] * 3 + ["auth"] + ["sig"] * 4
    assert all(pc.slot is None for pc in pcs[3:])


def test_unsigned_stream_through_7ffb_has_no_auth_class():
    items = [(packet(fn), k * 40) for k, fn in enumerate(range(0x7FF9, 0x7FFF))]
    assert classes(items) == ["ok"] * 6


def _meta(text: bytes) -> Lsd:
    return Lsd(LSD.dst, LSD.src, LSD.type, (b"\x11" + text).ljust(14, b" "))


def test_meta_change_on_superframe_boundary_is_legal():
    items = [(packet(i), i * 40) for i in range(6)] + [(packet(i, lsd=_meta(b"HI")), i * 40) for i in range(6, 9)]
    pcs = classify_packets(make_stream(items))
    changes = [pc for pc in pcs if pc.lsd_change]
    assert [pc.slot for pc in changes] == [6]
    assert not changes[0].lsd_change_illegal


def test_meta_change_off_boundary_is_illegal():
    items = [(packet(i), i * 40) for i in range(4)] + [(packet(i, lsd=_meta(b"HI")), i * 40) for i in range(4, 7)]
    changes = [pc for pc in classify_packets(make_stream(items)) if pc.lsd_change]
    assert [(pc.slot, pc.lsd_change_illegal) for pc in changes] == [(4, True)]


def test_src_change_on_boundary_is_illegal():
    other = Lsd(LSD.dst, LSD.src + 1, LSD.type, LSD.meta)
    items = [(packet(i), i * 40) for i in range(6)] + [(packet(6, lsd=other), 240)]
    changes = [pc for pc in classify_packets(make_stream(items)) if pc.lsd_change]
    assert changes[0].lsd_change_illegal


def test_codec_frames_with_gap():
    items = [(packet(0), 0), (packet(1), 40), (packet(3 | 0x8000), 120), (packet(0x8000), 125)]
    frames = codec_frames(make_stream(items))
    assert len(frames) == 8
    assert frames[0] == payload(0)[:8] and frames[1] == payload(0)[8:]
    assert frames[4:6] == [None, None]
    assert frames[6] == payload(3)[:8]


def test_codec_frames_repeat_conflict_and_bad_crc():
    items = [
        (packet(0), 0),
        (packet(0), 5),
        (corrupt(packet(1)), 40),
        (packet(2), 80),
        (packet(2, data=payload(2, salt=1)), 85),
    ]
    stream = make_stream(items)
    frames = codec_frames(stream)
    assert len(frames) == 6
    assert frames[2:4] == [None, None]
    assert frames[4] == payload(2)[:8]
    assert codec_frames(stream, decode_bad=True)[2] == payload(1)[:8]


def test_resent_last_frame_is_a_repeat():
    items = [(packet(0), 0), (packet(1 | 0x8000), 40), (packet(1 | 0x8000), 45)]
    assert classes(items) == ["ok", "ok", "repeat"]
