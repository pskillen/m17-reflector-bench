"""M17 address encoding (Part I, Appendix A).

A callsign of up to nine characters is a base-40 number whose first character is the least significant digit,
stored on the wire as six bytes, big-endian.
"""

from __future__ import annotations

import re

ALPHABET = " ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-/."
MAX_CHARS = 9
BROADCAST = 0xFFFFFFFFFFFF
RESERVED_START = 40**MAX_CHARS  # 0xEE6B28000000; values from here to BROADCAST - 1 are reserved
_INDEX = {char: i for i, char in enumerate(ALPHABET)}

# A callsign a reflector accepts from a client (mrefd README): optional digit, 1-2 letters, 1-2 digits, 1-4 letters,
# then an optional suffix after " ", ".", "/" or "-".
CLIENT_CALLSIGN_RE = re.compile(r"[0-9]?[A-Z]{1,2}[0-9]{1,2}[A-Z]{1,4}(?:[ ./-].*)?")
_SUFFIX_START = re.compile(r"[ ./-]")


class AddressError(ValueError):
    """A callsign that cannot be encoded."""


def base_callsign(call: str) -> str:
    """``call`` upper-cased, up to its first space, ``.``, ``/`` or ``-``: ``"n0call/p"`` -> ``"N0CALL"``."""
    text = call.strip().upper()
    return _SUFFIX_START.split(text, maxsplit=1)[0]


def encode_callsign(text: str) -> int:
    """Encode ``text`` (upper-cased) to its 48-bit address value."""
    call = text.upper()
    if not call:
        raise AddressError("empty callsign")
    if len(call) > MAX_CHARS:
        raise AddressError(f"callsign {text!r} is longer than {MAX_CHARS} characters")
    value = 0
    for char in reversed(call):
        index = _INDEX.get(char)
        if index is None:
            raise AddressError(f"callsign {text!r} has a character outside the M17 alphabet: {char!r}")
        value = value * 40 + index
    if value == 0:
        raise AddressError(f"callsign {text!r} encodes to the reserved value 0")
    return value


def decode_callsign(value: int) -> str:
    """Decode a 48-bit address value.

    Returns ``"BROADCAST"`` for the broadcast address, ``""`` for 0 and ``"#<12 hex digits>"`` for reserved values.
    Trailing spaces are stripped.
    """
    if value == BROADCAST:
        return "BROADCAST"
    if value == 0:
        return ""
    if not 0 < value < RESERVED_START:
        return f"#{value & BROADCAST:012X}"
    chars = []
    while value:
        value, index = divmod(value, 40)
        chars.append(ALPHABET[index])
    return "".join(chars).rstrip(" ")


def callsign_bytes(text: str) -> bytes:
    """Six wire bytes for ``text``; ``"BROADCAST"`` gives the broadcast address."""
    if text.upper() == "BROADCAST":
        return BROADCAST.to_bytes(6, "big")
    return encode_callsign(text).to_bytes(6, "big")


def callsign_from_bytes(raw: bytes) -> str:
    """Decode six wire bytes."""
    if len(raw) != 6:
        raise AddressError(f"an address is 6 bytes, got {len(raw)}")
    return decode_callsign(int.from_bytes(raw, "big"))
