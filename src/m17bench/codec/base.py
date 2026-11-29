"""What a voice codec backend offers: Codec 2 3200 frames (8 bytes, 64 bits) to and from 8 kHz mono s16le PCM."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

FRAME_BYTES = 8  # one Codec 2 3200 frame: 64 bits
FRAME_SAMPLES = 160  # 20 ms at 8 kHz
PCM_FRAME_BYTES = FRAME_SAMPLES * 2  # s16le
SAMPLE_RATE = 8000


class CodecError(RuntimeError):
    """A backend that failed to encode or decode (the message carries the tool's stderr where there is one)."""


@runtime_checkable
class Decoder(Protocol):
    name: str
    version: str

    def decode_frames(self, frames: list[bytes | None]) -> bytes:
        """s16le 8 kHz PCM, ``PCM_FRAME_BYTES`` per frame; a ``None`` (lost) frame gives that much output too."""
        ...


@runtime_checkable
class Encoder(Protocol):
    name: str
    version: str

    def encode_pcm(self, pcm: bytes) -> list[bytes]:
        """One 8-byte frame per 160 samples of s16le 8 kHz PCM (a short last frame is padded with silence)."""
        ...


def pad_pcm(pcm: bytes) -> bytes:
    """``pcm`` padded with zero samples to a whole number of frames."""
    if len(pcm) % 2:
        raise CodecError("PCM must be whole 16-bit samples")
    short = -len(pcm) % PCM_FRAME_BYTES
    return pcm + bytes(short)


def check_frames(frames: list[bytes | None]) -> None:
    for i, frame in enumerate(frames):
        if frame is not None and len(frame) != FRAME_BYTES:
            raise CodecError(f"frame {i} is {len(frame)} bytes, expected {FRAME_BYTES}")
