"""WAV files: mono, 16-bit, via the standard library."""

from __future__ import annotations

import wave
from pathlib import Path

from m17bench.codec.base import SAMPLE_RATE


def write_wav(path: Path, pcm: bytes, rate: int = SAMPLE_RATE) -> None:
    """Write s16le mono ``pcm`` to ``path`` (atomically: a ``.tmp`` sibling is renamed into place)."""
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    with wave.open(str(tmp), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    tmp.replace(path)
