"""An installed Codec 2 library (LGPL), loaded with ctypes only if present; never bundled or required.

Uses the library's public C API: ``codec2_create``, ``codec2_destroy``, ``codec2_samples_per_frame``,
``codec2_bits_per_frame``, ``codec2_encode`` and ``codec2_decode``. The 3200 bit/s mode is found by probing, not by a
hard-coded mode number: the first mode with 160 samples and 64 bits per frame. Lost frames decode as silence.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import threading

from m17bench.codec.base import FRAME_BYTES, FRAME_SAMPLES, PCM_FRAME_BYTES, CodecError, check_frames, pad_pcm

PROBE_MODES = range(10)
FRAME_BITS = FRAME_BYTES * 8


def _bind(lib: ctypes.CDLL) -> None:
    lib.codec2_create.argtypes = [ctypes.c_int]
    lib.codec2_create.restype = ctypes.c_void_p
    lib.codec2_destroy.argtypes = [ctypes.c_void_p]
    lib.codec2_destroy.restype = None
    lib.codec2_samples_per_frame.argtypes = [ctypes.c_void_p]
    lib.codec2_samples_per_frame.restype = ctypes.c_int
    lib.codec2_bits_per_frame.argtypes = [ctypes.c_void_p]
    lib.codec2_bits_per_frame.restype = ctypes.c_int
    lib.codec2_encode.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_void_p]
    lib.codec2_encode.restype = None
    lib.codec2_decode.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_char_p]
    lib.codec2_decode.restype = None


def _find_mode(lib: ctypes.CDLL) -> int | None:
    for mode in PROBE_MODES:
        state = lib.codec2_create(mode)
        if not state:
            continue
        try:
            if lib.codec2_samples_per_frame(state) == FRAME_SAMPLES and lib.codec2_bits_per_frame(state) == FRAME_BITS:
                return mode
        finally:
            lib.codec2_destroy(state)
    return None


class LibCodec2:
    """Decoder and Encoder backed by a system libcodec2. Each call uses a fresh codec state."""

    name = "libcodec2"
    version = "system"

    def __init__(self, lib: ctypes.CDLL, mode: int, path: str) -> None:
        self._lib = lib
        self.mode = mode
        self.path = path
        self._lock = threading.Lock()

    @classmethod
    def load(cls, path: str | None = None) -> LibCodec2 | None:
        """The library at ``path`` (default: found by name), or ``None`` when it is missing or has no 3200 mode."""
        return cls.probe(path)[0]

    @classmethod
    def probe(cls, path: str | None = None) -> tuple[LibCodec2 | None, str | None]:
        """``(backend, None)``, or ``(None, why_not)``."""
        name = path or ctypes.util.find_library("codec2")
        if not name:
            return None, "libcodec2 not installed"
        try:
            lib = ctypes.CDLL(name)
            _bind(lib)
        except (OSError, AttributeError) as exc:
            return None, f"cannot load {name}: {exc}"
        mode = _find_mode(lib)
        if mode is None:
            return None, f"{name} has no mode with {FRAME_SAMPLES} samples and {FRAME_BITS} bits per frame"
        return cls(lib, mode, name), None

    def _state(self) -> int:
        state = self._lib.codec2_create(self.mode)
        if not state:
            raise CodecError(f"codec2_create({self.mode}) failed")
        return state

    def decode_frames(self, frames: list[bytes | None]) -> bytes:
        check_frames(frames)
        out = bytearray()
        speech = (ctypes.c_short * FRAME_SAMPLES)()
        with self._lock:
            state = self._state()
            try:
                for frame in frames:
                    if frame is None:
                        out += bytes(PCM_FRAME_BYTES)
                        continue
                    self._lib.codec2_decode(state, speech, frame)
                    out += bytes(speech)
            finally:
                self._lib.codec2_destroy(state)
        return bytes(out)

    def encode_pcm(self, pcm: bytes) -> list[bytes]:
        pcm = pad_pcm(pcm)
        out: list[bytes] = []
        bits = ctypes.create_string_buffer(FRAME_BYTES)
        with self._lock:
            state = self._state()
            try:
                for at in range(0, len(pcm), PCM_FRAME_BYTES):
                    speech = (ctypes.c_short * FRAME_SAMPLES).from_buffer_copy(pcm[at : at + PCM_FRAME_BYTES])
                    self._lib.codec2_encode(state, bits, speech)
                    out.append(bits.raw)
            finally:
                self._lib.codec2_destroy(state)
        return out
