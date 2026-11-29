import pytest

from m17bench.protocol.address import encode_callsign
from m17bench.protocol.lsd import VOICE_3200, Lsd, MetaTextCollector, StreamType, decode_meta, encode_meta_text


def text_block(control: int, text: str) -> bytes:
    return bytes([control]) + text.encode().ljust(13, b" ")


def test_voice_3200_fields():
    t = StreamType.parse(VOICE_3200)
    assert t.to_json() == {
        "raw": 0x0005,
        "mode": "stream",
        "data": "voice",
        "encryption": "none",
        "subtype": 0,
        "can": 0,
        "signed": False,
    }


def test_signed_can15_aes():
    raw = 0x1 | (0b10 << 1) | (0b10 << 3) | (0b01 << 5) | (15 << 7) | (1 << 11)
    t = StreamType.parse(raw)
    assert (t.mode, t.data, t.encryption, t.subtype, t.can, t.signed) == ("stream", "voice", "aes", 1, 15, True)


def test_reserved_bits_are_ignored():
    assert StreamType.parse(0xF005).to_json() | {"raw": 0} == StreamType.parse(0x0005).to_json() | {"raw": 0}


def test_packet_mode_and_data_types():
    assert StreamType.parse(0x0000).mode == "packet"
    assert StreamType.parse(0x0003).data == "data"
    assert StreamType.parse(0x0007).data == "voice+data"
    assert StreamType.parse(0x0001).data == "reserved"


def test_lsd_round_trip_and_calls():
    lsd = Lsd(dst=encode_callsign("AB1CD"), src=encode_callsign("N0CALL"), type=VOICE_3200, meta=bytes(14))
    raw = lsd.to_bytes()
    assert len(raw) == 28
    again = Lsd.parse(raw)
    assert again == lsd
    assert (again.dst_call, again.src_call) == ("AB1CD", "N0CALL")


def test_decode_meta_one_text_block():
    meta = text_block(0x11, "HELLO")
    result = decode_meta(StreamType.parse(VOICE_3200), meta)
    assert result == {"kind": "text", "hex": meta.hex(), "control": 0x11, "text": "HELLO"}


def test_decode_meta_kinds():
    meta = bytes(14)
    assert decode_meta(StreamType.parse(0x0005 | (1 << 5)), meta)["kind"] == "gnss"
    assert decode_meta(StreamType.parse(0x0005 | (2 << 5)), meta)["kind"] == "extended_callsign"
    assert decode_meta(StreamType.parse(0x0005 | (3 << 5)), meta)["kind"] == "reserved"
    assert decode_meta(StreamType.parse(0x0005 | (2 << 3)), meta)["kind"] == "encrypted"
    assert decode_meta(StreamType.parse(VOICE_3200), meta)["text"] == ""


def test_collector_one_block():
    c = MetaTextCollector()
    c.feed(text_block(0x11, "HELLO"))
    assert c.complete
    assert c.text == "HELLO"


def test_collector_four_blocks_out_of_order():
    parts = ["0123456789ABC", "DEFGHIJKLMNOP", "QRSTUVWXYZ012", "345"]
    blocks = [text_block(0xF0 | (1 << i), p) for i, p in enumerate(parts)]
    c = MetaTextCollector()
    for i in (2, 0, 3):
        c.feed(blocks[i])
        assert not c.complete
    c.feed(blocks[1])
    assert c.complete
    assert c.text == "".join(parts)


def test_collector_ignores_no_text():
    c = MetaTextCollector()
    c.feed(bytes(14))
    assert not c.complete
    assert c.text == ""


@pytest.mark.parametrize(
    "text", ["HI", "ECHO N0CALL", "x" * 13, "y" * 14, "A quick test from AB1CD on module T", "z" * 52]
)
def test_meta_text_round_trips(text: str) -> None:
    blocks = encode_meta_text(text)
    assert len(blocks) == -(-len(text.encode()) // 13)
    bitmap = (1 << len(blocks)) - 1
    collector = MetaTextCollector()
    for i, block in enumerate(reversed(blocks)):
        assert len(block) == 14
        index = len(blocks) - 1 - i
        assert block[0] == bitmap << 4 | 1 << index
        collector.feed(block)
    assert collector.complete and collector.text == text


def test_meta_text_pads_with_spaces_and_counts_utf8_bytes() -> None:
    [block] = encode_meta_text("HI")
    assert block == bytes([0x11]) + b"HI" + b" " * 11
    assert len(encode_meta_text("\u00e9" * 7)) == 2  # 14 bytes of UTF-8
    assert encode_meta_text("") == []
    with pytest.raises(ValueError, match="52"):
        encode_meta_text("\u00e9" * 27)
