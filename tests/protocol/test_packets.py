import pytest

from m17bench.protocol.address import callsign_bytes, encode_callsign
from m17bench.protocol.crc import crc16
from m17bench.protocol.lsd import VOICE_3200, Lsd
from m17bench.protocol.packets import (
    Control,
    PacketError,
    PacketModePacket,
    StreamPacket,
    Unknown,
    build_ackn,
    build_conn,
    build_disc,
    build_disc_ack,
    build_lstn,
    build_nack,
    build_ping,
    build_pong,
    classify,
)

LSD = Lsd(dst=encode_callsign("AB1CD"), src=encode_callsign("N0CALL"), type=VOICE_3200, meta=bytes(14))
PAYLOAD = bytes(range(16))


def make_stream(fn: int = 0) -> StreamPacket:
    return StreamPacket.build(sid=0x1234, lsd=LSD, fn=fn, payload=PAYLOAD)


def test_stream_round_trip():
    pkt = make_stream(fn=0x8005)
    raw = pkt.to_bytes()
    assert len(raw) == 54
    assert raw[:4] == b"M17 "
    assert raw[4:6] == b"\x12\x34"
    again = StreamPacket.parse(raw)
    assert again == pkt
    assert again.crc_ok
    assert again.frame_number == 5
    assert again.last
    assert again.lsd.src_call == "N0CALL"


def test_crc_over_whole_stream_packet_is_zero():
    assert crc16(make_stream().to_bytes()) == 0


def test_flipped_payload_bit_fails_crc_without_raising():
    raw = bytearray(make_stream().to_bytes())
    raw[40] ^= 0x01
    pkt = StreamPacket.parse(bytes(raw))
    assert not pkt.crc_ok


def test_stream_parse_rejects_wrong_length_and_magic():
    raw = make_stream().to_bytes()
    with pytest.raises(PacketError):
        StreamPacket.parse(raw[:-1])
    with pytest.raises(PacketError):
        StreamPacket.parse(b"M17X" + raw[4:])


def test_stream_build_rejects_wrong_payload():
    with pytest.raises(PacketError):
        StreamPacket.build(sid=1, lsd=LSD, fn=0, payload=b"short")


def test_classify_stream():
    pkt = make_stream()
    assert classify(pkt.to_bytes()) == pkt


def test_packet_mode_parse_and_classify():
    lsf = LSD.to_bytes() + crc16(LSD.to_bytes()).to_bytes(2, "big")
    payload = b"\x05h\x00\x00"  # type, one byte of data, CRC
    raw = b"M17P" + lsf + payload
    assert len(raw) == 38
    pkt = classify(raw)
    assert isinstance(pkt, PacketModePacket)
    assert pkt.payload == payload
    assert pkt.lsf_crc_ok
    assert pkt.lsd == LSD
    assert pkt.to_bytes() == raw
    assert isinstance(classify(raw[:-1]), Unknown)
    with pytest.raises(PacketError):
        PacketModePacket.parse(raw[:-1])


CALL = callsign_bytes("N0CALL")


@pytest.mark.parametrize(
    ("built", "expected"),
    [
        (build_conn("N0CALL", "A"), b"CONN" + CALL + b"A"),
        (build_lstn("N0CALL", "Z"), b"LSTN" + CALL + b"Z"),
        (build_ping("N0CALL"), b"PING" + CALL),
        (build_pong("N0CALL"), b"PONG" + CALL),
        (build_disc("N0CALL"), b"DISC" + CALL),
        (build_ackn(), b"ACKN"),
        (build_nack(), b"NACK"),
        (build_disc_ack(), b"DISC"),
    ],
)
def test_control_bytes(built, expected):
    assert built == expected


def test_control_lengths():
    assert len(build_conn("N0CALL", "A")) == 11
    assert len(build_lstn("N0CALL", "A")) == 11
    assert len(build_ping("N0CALL")) == 10
    assert len(build_pong("N0CALL")) == 10
    assert len(build_disc("N0CALL")) == 10
    assert len(build_ackn()) == len(build_nack()) == len(build_disc_ack()) == 4


@pytest.mark.parametrize("module", ["a", "AB", "1", ""])
def test_bad_module_raises(module):
    with pytest.raises(ValueError):
        build_conn("N0CALL", module)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (build_conn("N0CALL", "A"), Control("CONN", "N0CALL", "A")),
        (build_lstn("AB1CD", "C"), Control("LSTN", "AB1CD", "C")),
        (build_ackn(), Control("ACKN")),
        (build_nack(), Control("NACK")),
        (build_ping("AB1CD"), Control("PING", "AB1CD")),
        (build_pong("N0CALL"), Control("PONG", "N0CALL")),
        (build_disc("N0CALL"), Control("DISC", "N0CALL")),
        (build_disc_ack(), Control("DISC_ACK")),
    ],
)
def test_classify_control(raw, expected):
    assert classify(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        make_stream().to_bytes() + b"\x01",  # 55-byte stream, reflector-to-reflector
        b"CONN" + CALL + b"A" * 27,  # 37-byte interlink CONN
        b"ACKN" + CALL + b"A" * 27,  # 37-byte interlink ACKN
        b"XYZW" + bytes(20),  # unknown magic
        b"M17Q" + bytes(20),  # unknown M17 magic
        b"\x01\x02\x03",  # too short
        b"CONN" + CALL + b"1",  # bad module
        b"PING" + CALL + b"\x00",  # wrong length
    ],
)
def test_classify_unknown_has_reason(raw):
    result = classify(raw)
    assert isinstance(result, Unknown)
    assert result.data == raw
    assert result.reason


def test_classify_never_raises_on_random_bytes():
    import random

    rng = random.Random(17)
    for _ in range(2000):
        size = rng.choice([0, 1, 3, 4, 10, 11, 37, 38, 54, 55, 100])
        magic = rng.choice([b"M17 ", b"M17P", b"CONN", b"PING", b"DISC", b"ACKN", b""])
        data = (magic + rng.randbytes(size))[:size] if size else b""
        classify(data)
