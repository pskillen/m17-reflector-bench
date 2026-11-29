"""Codec backends, WAV output and the derive hook. Real backends skip when absent."""

from __future__ import annotations

import wave
from pathlib import Path

import pytest
from codec import _codec_helpers as h
from codec._codec_helpers import rms, tone

from m17bench.codec import C2fxCli, CodecError, available, describe, make_derive, write_wav
from m17bench.codec.base import PCM_FRAME_BYTES
from m17bench.config import Config


@pytest.fixture
def fake_cli_dir(tmp_path: Path) -> Path:
    return h.fake_cli_dir(tmp_path)


@pytest.fixture
def failing_cli_dir(tmp_path: Path) -> Path:
    return h.failing_cli_dir(tmp_path)


@pytest.fixture
def real_cli() -> C2fxCli:
    return h.real_cli()


@pytest.fixture
def libcodec2():
    return h.libcodec2()


class FakeDecoder:
    name = "fake"
    version = "0.0"

    def __init__(self) -> None:
        self.calls: list[list[bytes | None]] = []

    def decode_frames(self, frames: list[bytes | None]) -> bytes:
        self.calls.append(frames)
        return bytes(PCM_FRAME_BYTES * len(frames))


class BrokenDecoder:
    name = "broken"
    version = "0.0"

    def decode_frames(self, frames: list[bytes | None]) -> bytes:
        raise CodecError("no good")


def frame(n: int) -> bytes:
    return bytes([n]) * 8


def test_wav_header_and_length(tmp_path: Path) -> None:
    pcm = tone(0.5)
    write_wav(tmp_path / "a.wav", pcm)
    with wave.open(str(tmp_path / "a.wav"), "rb") as w:
        assert (w.getnchannels(), w.getsampwidth(), w.getframerate()) == (1, 2, 8000)
        assert w.getnframes() == len(pcm) // 2
        assert w.readframes(w.getnframes()) == pcm
    assert not (tmp_path / "a.wav.tmp").exists()


def test_make_derive_writes_one_wav_per_decoder(tmp_path: Path) -> None:
    fake = FakeDecoder()
    frames = [frame(1), None, frame(2)]
    result = make_derive([fake, BrokenDecoder()])(tmp_path, frames)
    assert result["wav"] == {"fake": "audio.fake.wav"}
    assert result["decoders"]["fake"] == {"version": "0.0", "file": "audio.fake.wav", "error": None}
    assert result["decoders"]["broken"]["file"] is None and "no good" in result["decoders"]["broken"]["error"]
    assert fake.calls == [frames]
    with wave.open(str(tmp_path / "audio.fake.wav"), "rb") as w:
        assert w.getnframes() == 3 * 160
    assert not (tmp_path / "audio.broken.wav").exists()


def test_cli_splices_silence_where_frames_were_lost(fake_cli_dir: Path) -> None:
    cli = C2fxCli(fake_cli_dir)
    assert cli.missing() is None and cli.version == "cli"
    pcm = cli.decode_frames([frame(1), None, frame(2), frame(3), None, None, frame(4)])
    chunks = [pcm[i : i + PCM_FRAME_BYTES] for i in range(0, len(pcm), PCM_FRAME_BYTES)]
    assert [c[0] for c in chunks] == [1, 0, 2, 3, 0, 0, 4]
    assert all(len(set(c)) == 1 for c in chunks)


def test_cli_all_lost_needs_no_run(tmp_path: Path) -> None:
    assert C2fxCli(tmp_path / "nowhere").decode_frames([None, None]) == bytes(2 * PCM_FRAME_BYTES)


def test_cli_encode_pads_to_whole_frames(fake_cli_dir: Path) -> None:
    frames = C2fxCli(fake_cli_dir).encode_pcm(bytes(PCM_FRAME_BYTES * 2 + 10))
    assert frames == [bytes([0]) * 8, bytes([1]) * 8, bytes([2]) * 8]


def test_cli_failure_carries_stderr(failing_cli_dir: Path) -> None:
    with pytest.raises(CodecError, match="exited 3: boom"):
        C2fxCli(failing_cli_dir).decode_frames([frame(1)])


def test_registry_order_and_describe(fake_cli_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("M17BENCH_C2FX_CLI", raising=False)
    cfg = Config(codec={"c2fx_cli": str(fake_cli_dir), "libcodec2": "off"})
    [only] = available(cfg)
    assert only.name == "c2fx"
    entries = describe(cfg)
    assert [e["name"] for e in entries] == ["c2fx", "libcodec2"]
    assert entries[0]["found"] is True and entries[0]["path"] == str(fake_cli_dir)
    assert entries[1]["found"] is False and "turned off" in entries[1]["why_not"]

    nothing = describe(Config(codec={"c2fx_cli": None, "libcodec2": "/no/such/libcodec2.so"}))
    assert [e["found"] for e in nothing] == [False, False]
    assert "M17BENCH_C2FX_CLI" in nothing[0]["why_not"]


def test_env_names_the_cli(fake_cli_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("M17BENCH_C2FX_CLI", str(fake_cli_dir))
    assert available(Config(codec={"c2fx_cli": None, "libcodec2": "off"}))[0].name == "c2fx"


def test_real_cli_round_trip(real_cli: C2fxCli) -> None:
    pcm = tone(1.0)
    frames = real_cli.encode_pcm(pcm)
    assert len(frames) == 50 and all(len(f) == 8 for f in frames)
    out = real_cli.decode_frames(frames)
    assert len(out) == 50 * PCM_FRAME_BYTES
    assert rms(out) > 500
    lost = real_cli.decode_frames([*frames[:10], None, *frames[11:]])
    assert len(lost) == len(out) and lost[10 * PCM_FRAME_BYTES : 11 * PCM_FRAME_BYTES] == bytes(PCM_FRAME_BYTES)


def test_libcodec2_mode_and_tone(libcodec2) -> None:
    state = libcodec2._lib.codec2_create(libcodec2.mode)
    try:
        assert libcodec2._lib.codec2_samples_per_frame(state) == 160
        assert libcodec2._lib.codec2_bits_per_frame(state) == 64
    finally:
        libcodec2._lib.codec2_destroy(state)
    frames = libcodec2.encode_pcm(tone(1.0))
    assert len(frames) == 50
    out = libcodec2.decode_frames([*frames[:5], None, *frames[6:]])
    assert len(out) == 50 * PCM_FRAME_BYTES and rms(out) > 500
    assert out[5 * PCM_FRAME_BYTES : 6 * PCM_FRAME_BYTES] == bytes(PCM_FRAME_BYTES)


def test_both_decoders_give_equal_lengths(real_cli: C2fxCli, libcodec2) -> None:
    frames = real_cli.encode_pcm(tone(1.0))
    frames[7] = None
    assert len(real_cli.decode_frames(frames)) == len(libcodec2.decode_frames(frames)) == 50 * PCM_FRAME_BYTES
