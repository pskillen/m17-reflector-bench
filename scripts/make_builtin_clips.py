"""Rebuild the generated built-in clips (tone.c2, sweep.c2) with the c2fx encoder.

Usage: uv run python scripts/make_builtin_clips.py /path/to/c2fx/build

The files are headerless Codec 2 3200 bitstreams (8 bytes per 20 ms frame) written to
src/m17bench/store/builtin_clips/. The other built-ins are copied from c2fx's vectors/ (see the README there).
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
from scipy.signal import chirp

from m17bench.codec import C2fxCli, prepare_pcm
from m17bench.codec.base import SAMPLE_RATE
from m17bench.store.clips import encode_payloads

OUT = Path(__file__).resolve().parent.parent / "src" / "m17bench" / "store" / "builtin_clips"
AMPLITUDE = 10 ** (-6 / 20)  # -6 dBFS


def tone() -> np.ndarray:
    """1 kHz, 3 s."""
    t = np.arange(3 * SAMPLE_RATE) / SAMPLE_RATE
    return AMPLITUDE * np.sin(2 * np.pi * 1000 * t)


def sweep() -> np.ndarray:
    """A linear sweep from 300 Hz to 3000 Hz over 5 s."""
    t = np.arange(5 * SAMPLE_RATE) / SAMPLE_RATE
    return AMPLITUDE * chirp(t, f0=300, t1=t[-1], f1=3000, method="linear")


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__.strip().splitlines()[2], file=sys.stderr)
        return 2
    cli = C2fxCli(Path(argv[1]))
    if cli.missing():
        print(cli.missing(), file=sys.stderr)
        return 2
    for name, samples in (("tone", tone()), ("sweep", sweep())):
        payloads = encode_payloads(prepare_pcm(samples, SAMPLE_RATE, normalise=False), cli)
        path = OUT / f"{name}.c2"
        path.write_bytes(b"".join(payloads))
        print(f"{path}  {len(payloads) * 2} frames  c2fx {cli.version}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
