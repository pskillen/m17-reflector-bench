import pytest

from m17bench.protocol.address import (
    ALPHABET,
    BROADCAST,
    AddressError,
    callsign_bytes,
    callsign_from_bytes,
    decode_callsign,
    encode_callsign,
)


def test_ab1cd_both_ways():
    assert encode_callsign("AB1CD") == 0x9FDD51
    assert decode_callsign(0x9FDD51) == "AB1CD"


def test_lower_case_is_upper_cased():
    assert encode_callsign("ab1cd") == 0x9FDD51


@pytest.mark.parametrize("call", ["N0CALL", "M17-XYZ A", "AB1CD/P", "A.B-C/9", "999999999", "........."])
def test_round_trip(call):
    assert decode_callsign(encode_callsign(call)) == call
    assert callsign_from_bytes(callsign_bytes(call)) == call


def test_round_trip_whole_alphabet_in_nine_character_chunks():
    letters = ALPHABET[1:]  # a leading space would be fine but a trailing one is stripped
    for start in range(0, len(letters), 9):
        chunk = letters[start : start + 9]
        assert decode_callsign(encode_callsign(chunk)) == chunk


def test_bytes_are_six_big_endian():
    assert callsign_bytes("AB1CD") == bytes.fromhex("0000009fdd51")


def test_broadcast_zero_and_reserved_decode():
    assert decode_callsign(BROADCAST) == "BROADCAST"
    assert callsign_bytes("BROADCAST") == b"\xff" * 6
    assert decode_callsign(0) == ""
    assert decode_callsign(0xEE6B28000000) == "#EE6B28000000"
    assert decode_callsign(0xFFFFFFFFFFFE) == "#FFFFFFFFFFFE"


def test_largest_valid_value_decodes():
    assert decode_callsign(0xEE6B28000000 - 1) == "........."


@pytest.mark.parametrize("bad", ["", "AB_CD", "N0CALL!", "TENCHARSXX", "   "])
def test_bad_callsign_raises(bad):
    with pytest.raises(AddressError):
        encode_callsign(bad)


def test_wrong_length_bytes_raise():
    with pytest.raises(AddressError):
        callsign_from_bytes(b"\x00" * 5)
