import pytest

from m17bench.protocol.crc import crc16


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        (b"", 0xFFFF),
        (b"A", 0x206E),
        (b"123456789", 0x772B),
        (bytes(range(256)), 0x1C31),
    ],
)
def test_spec_vectors(data, expected):
    assert crc16(data) == expected


def test_crc_over_data_and_its_crc_is_zero():
    data = b"123456789"
    assert crc16(data + crc16(data).to_bytes(2, "big")) == 0


def test_running_crc_matches_one_shot():
    assert crc16(b"6789", init=crc16(b"12345")) == crc16(b"123456789")
