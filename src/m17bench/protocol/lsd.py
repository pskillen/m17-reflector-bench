"""Link Setup Data: DST, SRC, TYPE and META (Part I, LSF section)."""

from __future__ import annotations

from dataclasses import dataclass, field

from m17bench.protocol.address import decode_callsign

VOICE_3200 = 0x0005  # stream, voice, no encryption, META text, CAN 0

LSD_LEN = 28
META_LEN = 14
TEXT_BLOCK_LEN = 13
TEXT_MAX_BLOCKS = 4
TEXT_MAX_BYTES = TEXT_BLOCK_LEN * TEXT_MAX_BLOCKS  # 52

_DATA_TYPES = ("reserved", "data", "voice", "voice+data")
_ENCRYPTION = ("none", "scrambler", "aes", "other")
_META_KINDS = ("text", "gnss", "extended_callsign", "reserved")


@dataclass(frozen=True)
class StreamType:
    """The 16-bit TYPE field, split into its parts. Reserved bits 12-15 are ignored."""

    raw: int
    mode: str  # "stream" or "packet"
    data: str  # reserved, data, voice, voice+data
    encryption: str  # none, scrambler, aes, other
    subtype: int  # META type when encryption is none, else key length code
    can: int
    signed: bool

    @classmethod
    def parse(cls, raw: int) -> StreamType:
        raw &= 0xFFFF
        return cls(
            raw=raw,
            mode="stream" if raw & 0x1 else "packet",
            data=_DATA_TYPES[(raw >> 1) & 0x3],
            encryption=_ENCRYPTION[(raw >> 3) & 0x3],
            subtype=(raw >> 5) & 0x3,
            can=(raw >> 7) & 0xF,
            signed=bool((raw >> 11) & 0x1),
        )

    def to_json(self) -> dict:
        return {
            "raw": self.raw,
            "mode": self.mode,
            "data": self.data,
            "encryption": self.encryption,
            "subtype": self.subtype,
            "can": self.can,
            "signed": self.signed,
        }


@dataclass(frozen=True)
class Lsd:
    """28 bytes of Link Setup Data: 6-byte DST, 6-byte SRC, 2-byte TYPE, 14-byte META."""

    dst: int
    src: int
    type: int
    meta: bytes = field(default=bytes(META_LEN))

    def __post_init__(self) -> None:
        if len(self.meta) != META_LEN:
            raise ValueError(f"META is {META_LEN} bytes, got {len(self.meta)}")

    @classmethod
    def parse(cls, data: bytes) -> Lsd:
        if len(data) != LSD_LEN:
            raise ValueError(f"LSD is {LSD_LEN} bytes, got {len(data)}")
        return cls(
            dst=int.from_bytes(data[0:6], "big"),
            src=int.from_bytes(data[6:12], "big"),
            type=int.from_bytes(data[12:14], "big"),
            meta=bytes(data[14:28]),
        )

    def to_bytes(self) -> bytes:
        return self.dst.to_bytes(6, "big") + self.src.to_bytes(6, "big") + self.type.to_bytes(2, "big") + self.meta

    @property
    def dst_call(self) -> str:
        return decode_callsign(self.dst)

    @property
    def src_call(self) -> str:
        return decode_callsign(self.src)

    @property
    def stream_type(self) -> StreamType:
        return StreamType.parse(self.type)


def decode_meta(stream_type: StreamType, meta: bytes) -> dict:
    """Describe a META field. Text blocks also carry ``control`` and their ``text`` (trailing spaces stripped)."""
    if stream_type.encryption != "none":
        return {"kind": "encrypted", "hex": meta.hex()}
    kind = _META_KINDS[stream_type.subtype]
    result: dict = {"kind": kind, "hex": meta.hex()}
    if kind == "text":
        control = meta[0] if meta else 0
        result["control"] = control
        result["text"] = "" if control == 0 else meta[1:].decode("utf-8", errors="replace").rstrip(" ")
    return result


def encode_meta_text(text: str) -> list[bytes]:
    """META text blocks for ``text``: one 14-byte META field per block (control byte + 13 bytes of space-padded
    UTF-8). The control byte's high nibble is the bitmap of blocks used, the low nibble this block's bit. An empty
    text gives no blocks. Raises ``ValueError`` when the UTF-8 is over 52 bytes."""
    raw = text.encode("utf-8")
    if len(raw) > TEXT_MAX_BYTES:
        raise ValueError(f"META text is at most {TEXT_MAX_BYTES} bytes of UTF-8, got {len(raw)}")
    if not raw:
        return []
    count = -(-len(raw) // TEXT_BLOCK_LEN)
    raw = raw.ljust(count * TEXT_BLOCK_LEN, b" ")
    bitmap = (1 << count) - 1
    return [bytes([bitmap << 4 | 1 << i]) + raw[i * TEXT_BLOCK_LEN : (i + 1) * TEXT_BLOCK_LEN] for i in range(count)]


class MetaTextCollector:
    """Assembles a META text message from up to four 13-byte blocks, fed in any order."""

    def __init__(self) -> None:
        self._control = 0
        self._blocks: dict[int, bytes] = {}

    def feed(self, meta: bytes) -> None:
        if len(meta) != META_LEN or meta[0] == 0:
            return
        control = meta[0]
        self._control |= control
        for index in range(4):
            if control & (1 << index):
                self._blocks[index] = bytes(meta[1:])
                break

    @property
    def complete(self) -> bool:
        high = self._control >> 4
        return high != 0 and high == (self._control & 0xF)

    @property
    def text(self) -> str:
        raw = b"".join(self._blocks[i] for i in sorted(self._blocks))
        return raw.decode("utf-8", errors="replace").rstrip(" ")
