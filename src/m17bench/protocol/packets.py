"""M17 internet-interface datagrams (Part II): stream packets, packet-mode packets and reflector control packets.

Everything here is pure: it turns bytes into values and back. ``classify`` sorts any received datagram and never
raises.
"""

from __future__ import annotations

from dataclasses import dataclass

from m17bench.protocol.address import callsign_bytes, callsign_from_bytes
from m17bench.protocol.crc import crc16
from m17bench.protocol.lsd import LSD_LEN, Lsd

STREAM_MAGIC = b"M17 "
PACKET_MAGIC = b"M17P"
STREAM_LEN = 54
PEER_STREAM_LEN = 55  # stream packet with the reflector-to-reflector hop byte
PAYLOAD_LEN = 16
LSF_LEN = 30
PACKET_MIN_PAYLOAD = 4
PACKET_MAX_PAYLOAD = 825
PACKET_MIN_LEN = len(PACKET_MAGIC) + LSF_LEN + PACKET_MIN_PAYLOAD  # 38
PACKET_MAX_LEN = len(PACKET_MAGIC) + LSF_LEN + PACKET_MAX_PAYLOAD
PEER_CONTROL_LEN = 37  # reflector interlink CONN / ACKN

FN_LAST = 0x8000
FN_MASK = 0x7FFF

CONTROL_KINDS = ("CONN", "LSTN", "ACKN", "NACK", "PING", "PONG", "DISC", "DISC_ACK", "PEER_CONN", "PEER_ACKN")


class PacketError(ValueError):
    """A datagram that is not the packet it was parsed as."""


@dataclass(frozen=True)
class StreamPacket:
    """A 54-byte ``M17 `` stream packet."""

    sid: int
    lsd: Lsd
    fn: int
    payload: bytes
    crc: int

    @property
    def frame_number(self) -> int:
        return self.fn & FN_MASK

    @property
    def last(self) -> bool:
        return bool(self.fn & FN_LAST)

    @property
    def crc_ok(self) -> bool:
        return crc16(self._body()) == self.crc

    def _body(self) -> bytes:
        return (
            STREAM_MAGIC + self.sid.to_bytes(2, "big") + self.lsd.to_bytes() + self.fn.to_bytes(2, "big") + self.payload
        )

    @classmethod
    def parse(cls, data: bytes) -> StreamPacket:
        """Parse a stream packet. Raises ``PacketError`` on a wrong length or magic, never on a bad CRC."""
        if len(data) != STREAM_LEN:
            raise PacketError(f"a stream packet is {STREAM_LEN} bytes, got {len(data)}")
        if data[0:4] != STREAM_MAGIC:
            raise PacketError(f"not a stream packet: magic {bytes(data[0:4])!r}")
        return cls(
            sid=int.from_bytes(data[4:6], "big"),
            lsd=Lsd.parse(bytes(data[6:34])),
            fn=int.from_bytes(data[34:36], "big"),
            payload=bytes(data[36:52]),
            crc=int.from_bytes(data[52:54], "big"),
        )

    @classmethod
    def build(cls, sid: int, lsd: Lsd, fn: int, payload: bytes) -> StreamPacket:
        """Make a stream packet with its CRC computed."""
        if len(payload) != PAYLOAD_LEN:
            raise PacketError(f"a stream payload is {PAYLOAD_LEN} bytes, got {len(payload)}")
        draft = cls(sid=sid & 0xFFFF, lsd=lsd, fn=fn & 0xFFFF, payload=bytes(payload), crc=0)
        return cls(sid=draft.sid, lsd=lsd, fn=draft.fn, payload=draft.payload, crc=crc16(draft._body()))

    def to_bytes(self) -> bytes:
        return self._body() + self.crc.to_bytes(2, "big")


@dataclass(frozen=True)
class PacketModePacket:
    """An ``M17P`` packet-mode packet: 30-byte LSF plus a 4-825 byte payload."""

    lsf: bytes
    payload: bytes

    @property
    def lsd(self) -> Lsd:
        return Lsd.parse(self.lsf[:LSD_LEN])

    @property
    def lsf_crc_ok(self) -> bool:
        return crc16(self.lsf) == 0

    @classmethod
    def parse(cls, data: bytes) -> PacketModePacket:
        if data[0:4] != PACKET_MAGIC:
            raise PacketError(f"not a packet-mode packet: magic {bytes(data[0:4])!r}")
        if not PACKET_MIN_LEN <= len(data) <= PACKET_MAX_LEN:
            raise PacketError(f"a packet-mode packet is {PACKET_MIN_LEN}-{PACKET_MAX_LEN} bytes, got {len(data)}")
        return cls(lsf=bytes(data[4:34]), payload=bytes(data[34:]))

    def to_bytes(self) -> bytes:
        return PACKET_MAGIC + self.lsf + self.payload


@dataclass(frozen=True)
class Control:
    """A reflector control packet. ``kind`` is one of ``CONTROL_KINDS``."""

    kind: str
    callsign: str | None = None
    module: str | None = None


@dataclass(frozen=True)
class Unknown:
    """A datagram ``classify`` could not place, with the reason."""

    data: bytes
    reason: str


def _module_byte(module: str) -> bytes:
    if len(module) != 1 or not ("A" <= module <= "Z"):
        raise ValueError(f"a module is one letter A-Z, got {module!r}")
    return module.encode("ascii")


def build_conn(callsign: str, module: str) -> bytes:
    return b"CONN" + callsign_bytes(callsign) + _module_byte(module)


def build_lstn(callsign: str, module: str) -> bytes:
    return b"LSTN" + callsign_bytes(callsign) + _module_byte(module)


def build_ping(callsign: str) -> bytes:
    return b"PING" + callsign_bytes(callsign)


def build_pong(callsign: str) -> bytes:
    return b"PONG" + callsign_bytes(callsign)


def build_disc(callsign: str) -> bytes:
    return b"DISC" + callsign_bytes(callsign)


def build_ackn() -> bytes:
    return b"ACKN"


def build_nack() -> bytes:
    return b"NACK"


def build_disc_ack() -> bytes:
    return b"DISC"


def _classify_control(magic: bytes, data: bytes) -> Control | Unknown:
    size = len(data)
    name = magic.decode("ascii")
    if magic in (b"CONN", b"LSTN"):
        if size == 11:
            module = chr(data[10])
            if not "A" <= module <= "Z":
                return Unknown(data, f"{name} with module byte 0x{data[10]:02X} outside A-Z")
            return Control(name, callsign_from_bytes(data[4:10]), module)
        if size == PEER_CONTROL_LEN and magic == b"CONN":
            return Unknown(data, "37-byte CONN is a reflector interlink packet, not handled by a client")
    elif magic in (b"ACKN", b"NACK"):
        if size == 4:
            return Control(name)
        if size == PEER_CONTROL_LEN and magic == b"ACKN":
            return Unknown(data, "37-byte ACKN is a reflector interlink packet, not handled by a client")
    elif magic in (b"PING", b"PONG"):
        if size == 10:
            return Control(name, callsign_from_bytes(data[4:10]))
    elif magic == b"DISC":
        if size == 10:
            return Control("DISC", callsign_from_bytes(data[4:10]))
        if size == 4:
            return Control("DISC_ACK")
    return Unknown(data, f"{name} packet of unexpected length {size}")


_CONTROL_MAGICS = {b"CONN", b"LSTN", b"ACKN", b"NACK", b"PING", b"PONG", b"DISC"}


def classify(datagram: bytes) -> StreamPacket | PacketModePacket | Control | Unknown:
    """Sort a received datagram. Never raises: anything unrecognised comes back as ``Unknown`` with a reason."""
    data = bytes(datagram)
    try:
        if len(data) < 4:
            return Unknown(data, f"too short for a magic ({len(data)} bytes)")
        magic = data[0:4]
        if magic == STREAM_MAGIC:
            if len(data) == STREAM_LEN:
                return StreamPacket.parse(data)
            if len(data) == PEER_STREAM_LEN:
                return Unknown(data, "55-byte stream packet is reflector-to-reflector only")
            return Unknown(data, f"stream packet of unexpected length {len(data)}")
        if magic == PACKET_MAGIC:
            if PACKET_MIN_LEN <= len(data) <= PACKET_MAX_LEN:
                return PacketModePacket.parse(data)
            return Unknown(data, f"packet-mode packet of unexpected length {len(data)}")
        if magic in _CONTROL_MAGICS:
            return _classify_control(magic, data)
        if magic.startswith(b"M17"):
            return Unknown(data, f"unknown M17 magic {magic!r}")
        return Unknown(data, f"unknown magic {magic!r}")
    except Exception as exc:  # noqa: BLE001 - classify must never raise
        return Unknown(data, f"parse error: {exc}")
