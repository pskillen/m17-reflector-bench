"""read_wav, prepare_pcm and WAV clips. Files are written in tmp_path; the real encoder test skips without c2fx."""

from __future__ import annotations

import wave
from pathlib import Path

import numpy as np
import pytest
from codec import _codec_helpers as h
from scipy.io import wavfile

from m17bench.codec import C2fxCli, encoders, prepare_pcm, read_wav
from m17bench.config import Config
from m17bench.store import ClipError, ClipStore


def sine(rate: int, seconds: float, hz: float = 440.0, amp: float = 0.5) -> np.ndarray:
    t = np.arange(int(rate * seconds)) / rate
    return amp * np.sin(2 * np.pi * hz * t)


def test_read_wav_16_bit(tmp_path: Path) -> None:
    wavfile.write(tmp_path / "a.wav", 8000, (sine(8000, 0.1) * 32767).astype(np.int16))
    rate, x = read_wav(tmp_path / "a.wav")
    assert rate == 8000 and x.dtype == np.float64 and len(x) == 800
    assert abs(np.max(np.abs(x)) - 0.5) < 0.01


def test_read_wav_24_bit(tmp_path: Path) -> None:
    # scipy writes no 24-bit files, so this one is written with the standard library
    ints = (sine(16000, 0.1) * (2**23 - 1)).astype("<i4")
    raw = b"".join(int(v).to_bytes(4, "little", signed=True)[:3] for v in ints)
    with wave.open(str(tmp_path / "a.wav"), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(3)
        w.setframerate(16000)
        w.writeframes(raw)
    rate, x = read_wav(tmp_path / "a.wav")
    assert rate == 16000 and len(x) == 1600 and abs(np.max(np.abs(x)) - 0.5) < 0.01


def test_read_wav_float32(tmp_path: Path) -> None:
    wavfile.write(tmp_path / "a.wav", 44100, sine(44100, 0.1).astype(np.float32))
    rate, x = read_wav(tmp_path / "a.wav")
    assert rate == 44100 and abs(np.max(np.abs(x)) - 0.5) < 0.01


def test_read_wav_stereo_is_mixed_to_mono(tmp_path: Path) -> None:
    left = (sine(8000, 0.1) * 32767).astype(np.int16)
    wavfile.write(tmp_path / "a.wav", 8000, np.stack([left, np.zeros_like(left)], axis=1))
    _rate, x = read_wav(tmp_path / "a.wav")
    assert x.ndim == 1 and len(x) == 800 and abs(np.max(np.abs(x)) - 0.25) < 0.01


def test_read_wav_refuses_junk(tmp_path: Path) -> None:
    (tmp_path / "a.wav").write_bytes(b"not a wav at all")
    with pytest.raises(ValueError, match="not a readable WAV"):
        read_wav(tmp_path / "a.wav")


def test_prepare_pcm_from_48k() -> None:
    pcm = prepare_pcm(sine(48000, 1.01), 48000)
    samples = np.frombuffer(pcm, dtype="<i2")
    assert len(samples) == 8320  # 8080 samples at 8 kHz, padded to whole 320-sample blocks
    peak_db = 20 * np.log10(np.max(np.abs(samples)) / 32767)
    assert abs(peak_db - -3.0) < 0.05
    loud = np.frombuffer(prepare_pcm(sine(8000, 0.08), 8000, normalise=False), dtype="<i2")
    assert abs(np.max(np.abs(loud)) / 32767 - 0.5) < 0.01


def test_encoders_lists_found_backends(tmp_path: Path) -> None:
    cfg = Config(codec={"c2fx_cli": str(h.fake_cli_dir(tmp_path)), "libcodec2": "off"})
    [enc] = encoders(cfg)
    assert enc.name == "c2fx"


def test_wav_clip_with_fake_c2fx_drops_the_startup_frame(tmp_path: Path) -> None:
    wavfile.write(tmp_path / "a.wav", 8000, (sine(8000, 0.08) * 32767).astype(np.int16))  # 640 samples, 4 frames
    clip = ClipStore(tmp_path / "data").add_file(tmp_path / "a.wav", encoder=C2fxCli(h.fake_cli_dir(tmp_path)))
    # the fake encoder numbers its frames 0..4 for 5 frames in; frame 0 (start-up) is dropped
    assert clip.payloads == [bytes([1]) * 8 + bytes([2]) * 8, bytes([3]) * 8 + bytes([4]) * 8]
    assert clip.card["kind"] == "wav" and clip.card["normalised"] is True
    assert clip.card["encoder"]["name"] == "c2fx"


def test_wav_clip_bad_file_is_a_clip_error(tmp_path: Path) -> None:
    (tmp_path / "a.wav").write_bytes(b"RIFF....junk")
    with pytest.raises(ClipError, match="a.wav: "):
        ClipStore(tmp_path).add_file(tmp_path / "a.wav", encoder=C2fxCli(h.fake_cli_dir(tmp_path)))


def test_wav_clip_with_real_c2fx(tmp_path: Path) -> None:
    cli = h.real_cli()
    wavfile.write(tmp_path / "a.wav", 48000, (sine(48000, 1.0) * 20000).astype(np.int16))
    clip = ClipStore(tmp_path / "data").add_file(tmp_path / "a.wav", encoder=cli)
    assert len(clip.payloads) == 25 and clip.card["duration_s"] == 1.0
    assert all(len(p) == 16 for p in clip.payloads)
