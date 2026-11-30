"""The decoder check: the same codec frames through two or more decoders, and how far apart their audio is.

Two decoders that agree bit for bit on the frames can still make different audio (a different Codec 2 build, a
different way of filling a lost frame). This measures that, so a difference heard between two takes can be put down to
the bits or to the decoder.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from itertools import combinations
from typing import TYPE_CHECKING

from m17bench.codec.base import Decoder

if TYPE_CHECKING:  # numpy loads on first use, so the CLI starts without it
    import numpy as np


def _pcm(decoder: Decoder, frames: list[bytes | None]) -> np.ndarray:
    import numpy as np

    data = decoder.decode_frames(frames)
    return np.frombuffer(data[: len(data) // 2 * 2], dtype="<i2").astype(np.float64)


def compare_pcm(a: np.ndarray, b: np.ndarray) -> dict:
    """How far apart two decodes are, on the shorter length: ``samples``, ``max_abs``, ``rms`` (of the difference)
    and ``snr_db`` (the two signals' mean power over the difference's power; ``None`` when they are identical)."""
    import numpy as np

    n = min(len(a), len(b))
    diff = a[:n] - b[:n]
    noise = float(np.mean(diff * diff)) if n else 0.0
    if noise == 0.0:
        return {"samples": n, "max_abs": 0, "rms": 0.0, "snr_db": None}
    signal = float(np.mean((a[:n] * a[:n] + b[:n] * b[:n]) / 2))
    return {
        "samples": n,
        "max_abs": int(np.max(np.abs(diff))),
        "rms": round(math.sqrt(noise), 3),
        "snr_db": round(10 * math.log10(signal / noise), 2),
    }


def compare_decoders(frames: list[bytes | None], decoders: Sequence[Decoder]) -> dict:
    """Decode ``frames`` with each decoder and compare every pair.

    Returns ``{"decoders": [{"name", "version"}], "pairs": [{"a", "b", "samples", "max_abs", "rms", "snr_db"}]}``.
    ``ValueError`` with fewer than two decoders; a decoder's ``CodecError`` passes through.
    """
    if len(decoders) < 2:
        found = ", ".join(d.name for d in decoders) or "none"
        raise ValueError(f"needs two decoders; found: {found}")
    pcm = [_pcm(d, frames) for d in decoders]
    pairs = [
        {"a": decoders[i].name, "b": decoders[j].name, **compare_pcm(pcm[i], pcm[j])}
        for i, j in combinations(range(len(decoders)), 2)
    ]
    return {"decoders": [{"name": d.name, "version": d.version} for d in decoders], "pairs": pairs}
