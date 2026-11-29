import pytest
from _streams_helpers import payload

from m17bench.streams.compare import compare


def frames(n, start=0):
    return [(start + i, payload(i)) for i in range(n)]


def test_equal():
    r = compare(frames(10), frames(10))
    assert r["matched"] == 10 and r["expected"] == 10 and r["bit_errors"] == 0
    assert r["first_mismatch"] is None and r["offset"] == 0 and r["whole"] is True


def test_one_bit_flipped():
    b = frames(10)
    flipped = bytearray(b[4][1])
    flipped[10] ^= 0x01
    b[4] = (4, bytes(flipped))
    r = compare(frames(10), b)
    assert r["bit_errors"] == 1 and r["matched"] == 9 and r["first_mismatch"] == 4
    assert r["frames"][4] == {"slot": 4, "status": "differ", "bits": [0, 1]}
    assert r["whole"] is False


def test_offset_three_frames_auto():
    a = frames(20)
    b = [(slot + 3, data) for slot, data in a]
    assert compare(a, b)["whole"] is False
    r = compare(a, b, align="auto")
    assert r["offset"] == 3 and r["matched"] == 20 and r["whole"] is True


def test_missing_and_shorter_side_whole():
    a = frames(10)
    b = frames(6)
    r = compare(a, b)
    assert [f["status"] for f in r["frames"][6:]] == ["missing_b"] * 4
    assert r["matched"] == 6 and r["expected"] == 10 and r["first_mismatch"] == 6
    assert r["whole"] is True  # every frame of the shorter side matches
    assert compare(b, a)["frames"][-1]["status"] == "missing_a"


def test_bad_align():
    with pytest.raises(ValueError):
        compare([], [], align="sideways")
