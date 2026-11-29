"""The M17 16-bit CRC (Part I, CRC section).

Polynomial 0x5935, initial value 0xFFFF, most significant bit first, no reflection and no final XOR.
"""

from __future__ import annotations

POLY = 0x5935


def _make_table() -> tuple[int, ...]:
    table = []
    for byte in range(256):
        value = byte << 8
        for _ in range(8):
            value = ((value << 1) ^ POLY) if value & 0x8000 else (value << 1)
            value &= 0xFFFF
        table.append(value)
    return tuple(table)


_TABLE = _make_table()


def crc16(data: bytes, init: int = 0xFFFF) -> int:
    """Return the M17 CRC of ``data``. Pass a previous result as ``init`` to continue a running CRC."""
    crc = init & 0xFFFF
    for byte in data:
        crc = ((crc << 8) & 0xFFFF) ^ _TABLE[(crc >> 8) ^ byte]
    return crc
