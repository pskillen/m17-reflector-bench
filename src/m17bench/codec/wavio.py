"""WAV files: write mono 16-bit with the standard library; read any common WAV with scipy and prepare it for the encoder."""

from __future__ import annotations

import io
import wave
from math import gcd
from pathlib import Path
from typing import TYPE_CHECKING

from m17bench.codec.base import FRAME_SAMPLES, SAMPLE_RATE

if TYPE_CHECKING:  # numpy and scipy load only when a WAV is read (scipy.signal costs seconds at start-up)
    import numpy as np

PEAK_DBFS = -3.0
BLOCK_SAMPLES = 2 * FRAME_SAMPLES  # one stream payload: 40 ms at 8 kHz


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


def wav_bytes(pcm: bytes, rate: int = SAMPLE_RATE) -> bytes:
    """s16le mono ``pcm`` as the bytes of a WAV file."""
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return out.getvalue()


def read_wav(path: Path) -> tuple[int, np.ndarray]:
    """``(rate, samples)``: any integer depth or float WAV, mono or multi-channel, as float64 mono in [-1, 1].

    Raises ``ValueError`` (in plain words) for a file that is not a WAV scipy can read.
    """
    import numpy as np
    from scipy.io import wavfile

    try:
        rate, data = wavfile.read(str(path))
    except (ValueError, EOFError, OSError) as exc:  # scipy raises these for truncated or unknown formats
        raise ValueError(f"not a readable WAV file: {exc}") from None
    if data.size == 0:
        raise ValueError("the WAV file holds no samples")
    if data.dtype == np.uint8:
        samples = (data.astype(np.float64) - 128.0) / 128.0
    elif np.issubdtype(data.dtype, np.integer):
        samples = data.astype(np.float64) / -float(np.iinfo(data.dtype).min)  # 24-bit arrives left-justified
    elif np.issubdtype(data.dtype, np.floating):
        samples = data.astype(np.float64)
    else:
        raise ValueError(f"unsupported WAV sample type {data.dtype}")
    if samples.ndim == 2:
        samples = samples.mean(axis=1)
    return int(rate), np.clip(samples, -1.0, 1.0)


def prepare_pcm(samples: np.ndarray, rate: int, *, normalise: bool = True) -> bytes:
    """s16le 8 kHz mono PCM, zero-padded to whole 40 ms blocks; peak at ``PEAK_DBFS`` when ``normalise``."""
    import numpy as np
    from scipy.signal import resample_poly

    if rate <= 0:
        raise ValueError(f"sample rate {rate} is not valid")
    x = np.asarray(samples, dtype=np.float64)
    if rate != SAMPLE_RATE:
        g = gcd(SAMPLE_RATE, rate)
        x = resample_poly(x, SAMPLE_RATE // g, rate // g)
    peak = float(np.max(np.abs(x))) if x.size else 0.0
    if normalise and peak > 0:
        x = x * (10 ** (PEAK_DBFS / 20) / peak)
    x = np.clip(x, -1.0, 1.0)
    pcm = np.round(x * 32767).astype("<i2")
    short = -len(pcm) % BLOCK_SAMPLES
    if short:
        pcm = np.concatenate([pcm, np.zeros(short, dtype="<i2")])
    return pcm.tobytes()
