import json

from _streams_helpers import LSD, clean, corrupt, make_stream, packet

from m17bench.protocol.lsd import Lsd
from m17bench.streams.analysis import analyse


def report(items, **kw):
    kw.setdefault("module", "T")
    return analyse(make_stream(items), **kw)


def test_trailer_regression_clean_78_frames():
    r = report(clean(78))
    assert r["frames"]["last_fn"] == 77
    assert r["frames"]["first_fn"] == 0
    assert r["frames"]["expected"] == 78 and r["frames"]["ok"] == 78
    assert r["frames"]["trailer"] == 1
    assert r["packets"] == 79
    assert r["verdict"]["whole"] is True and r["verdict"]["reasons"] == []


def test_header_fields():
    r = report(clean(78), own_call="N0CALL")
    assert r["schema"] == 1 and r["link"] == "m17-m17" and r["module"] == "T"
    assert r["sid"] == "ac2b" and r["src"] == "N0CALL" and r["dst"] == "BROADCAST"
    assert r["type"] == {"raw": "0x0005", "mode": "stream", "data": "voice", "encryption": "none", "can": 0,
                         "signed": False}  # fmt: skip
    assert r["meta"] == {"kind": "text", "text": ""}
    assert r["started_utc"] == "2026-11-29T15:45:32.086793Z"
    assert r["duration_s"] == 3.085  # last arrival is the trailer, 5 ms after frame 77
    assert r["ended_by"] == "end_bit"
    assert r["self"] is True
    assert "id" not in r and "files" not in r and "decoders" not in r
    json.dumps(r)


def test_meta_text_is_collected():
    meta = Lsd(LSD.dst, LSD.src, LSD.type, (b"\x11" + b"HELLO").ljust(14, b" "))
    r = report([(packet(i, lsd=meta), i * 40) for i in range(6)])
    assert r["meta"] == {"kind": "text", "text": "HELLO"}


def test_gap_fails_verdict():
    items = [(packet(i), i * 40) for i in range(12)] + [(packet(i), i * 40) for i in range(14, 40)]
    items += [(packet(41 | 0x8000), 41 * 40)]
    r = report(items)
    assert r["frames"]["missing"] == [12, 13, 40]
    assert r["frames"]["expected"] == 42 and r["frames"]["ok"] == 39
    assert r["verdict"]["whole"] is False
    assert r["verdict"]["reasons"] == ["3 frames missing: 12, 13, 40"]


def test_repeats_do_not_fail_verdict():
    items = [(packet(0), 0), (packet(1), 40), (packet(1), 41), (packet(2 | 0x8000), 80)]
    r = report(items)
    assert r["frames"]["repeats"] == 1 and r["verdict"]["whole"] is True


def test_conflict_and_crc_fail_fail_verdict():
    conflict = [(packet(0), 0), (packet(0, data=bytes(16)), 5), (packet(1), 40)]
    assert report(conflict)["frames"]["conflicts"] == 1
    assert report(conflict)["verdict"]["whole"] is False
    bad = [(packet(0), 0), (corrupt(packet(1)), 40), (packet(1), 42), (packet(2), 80)]
    r = report(bad)
    assert r["frames"]["crc_fail"] == 1 and r["frames"]["missing"] == []
    assert r["verdict"]["reasons"] == ["1 packet failed the CRC"]


def test_timing_percentiles():
    gaps = [40.0] * 18 + [30.0, 50.0]  # 21 packets
    t, items = 0.0, [(packet(0), 0.0)]
    for i, g in enumerate(gaps, start=1):
        t += g
        items.append((packet(i), t))
    timing = report(items)["timing"]
    assert timing["interarrival_ms"] == {
        "mean": 40.0,
        "p50": 40.0,
        "p95": 40.5,
        "max": 50.0,
    }  # linear interpolation: 40 + 0.05 * 10
    assert timing["late_frames"] == 0


def test_late_frame_fails_verdict():
    items = [(packet(0), 0), (packet(1), 40), (packet(2), 80 + 61), (packet(3), 120 + 61)]
    r = report(items)
    assert r["timing"]["late_frames"] == 2
    assert r["verdict"]["whole"] is False
    assert r["verdict"]["reasons"] == ["2 frames more than 60 ms late: 2, 3"]


def test_out_of_order_counts_late():
    r = report([(packet(0), 0), (packet(2), 80), (packet(1), 81), (packet(3), 120)])
    assert r["frames"]["late"] == 1 and r["frames"]["missing"] == []
    assert r["verdict"]["whole"] is False


def test_timing_null_for_one_packet_or_synthetic():
    assert report([(packet(0), 0)])["timing"] is None
    r = report(clean(10), synthetic_timing=True)
    assert r["timing"] is None and r["duration_s"] == 0.4


def test_illegal_lsd_change_counted():
    other = Lsd(LSD.dst, LSD.src, LSD.type, (b"\x11" + b"X").ljust(14, b" "))
    r = report([(packet(0), 0), (packet(1), 40), (packet(2, lsd=other), 80)])
    assert r["frames"]["lsd_changes"] == 1 and r["frames"]["lsd_changes_illegal"] == 1


def test_signed_report_counts():
    signed = Lsd(LSD.dst, LSD.src, LSD.type | 0x0800, LSD.meta)
    items = [(packet(i, lsd=signed), i * 40) for i in range(3)]
    items += [(packet(fn, lsd=signed), 120 + k * 40) for k, fn in enumerate((0x7FFB, 0x7FFC, 0x7FFD, 0x7FFE, 0xFFFF))]
    r = report(items)
    assert r["frames"]["auth"] == 1 and r["frames"]["sig"] == 4 and r["frames"]["last_fn"] == 2
    assert r["type"]["signed"] is True
