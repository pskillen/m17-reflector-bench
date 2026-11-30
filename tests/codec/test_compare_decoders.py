"""The decoder check: the same frames through two decoders, and how far apart the audio is. Fakes run everywhere; the
real pair skips unless both the c2fx CLI and libcodec2 are found."""

from __future__ import annotations

import json
import math
from array import array
from pathlib import Path

import pytest
from codec import _codec_helpers as h
from codec._codec_helpers import tone
from streams._streams_helpers import clean, make_stream

from m17bench.cli import main
from m17bench.codec.base import PCM_FRAME_BYTES
from m17bench.codec.compare import compare_decoders
from m17bench.store import RecordingStore


class Constant:
    """A decoder whose every sample is ``level``."""

    version = "1.0"

    def __init__(self, name: str, level: int) -> None:
        self.name, self.level = name, level
        self.seen: list[list[bytes | None]] = []

    def decode_frames(self, frames: list[bytes | None]) -> bytes:
        self.seen.append(frames)
        return array("h", [self.level] * (PCM_FRAME_BYTES // 2) * len(frames)).tobytes()


FRAMES: list[bytes | None] = [bytes([i]) * 8 for i in range(10)] + [None]


def test_a_known_offset_gives_the_expected_numbers() -> None:
    a, b = Constant("one", 1000), Constant("two", 1010)
    result = compare_decoders(FRAMES, [a, b])
    assert result["decoders"] == [{"name": "one", "version": "1.0"}, {"name": "two", "version": "1.0"}]
    [pair] = result["pairs"]
    assert pair["a"] == "one" and pair["b"] == "two"
    assert pair["samples"] == 11 * 160 and pair["max_abs"] == 10 and pair["rms"] == 10.0
    expected = 10 * math.log10(((1000**2 + 1010**2) / 2) / 100)
    assert pair["snr_db"] == round(expected, 2)
    assert a.seen == [FRAMES] and b.seen == [FRAMES]  # lost frames reach each decoder as None


def test_identical_audio_has_no_snr_and_pairs_cover_every_two() -> None:
    result = compare_decoders(FRAMES, [Constant("one", 5), Constant("two", 5), Constant("three", 7)])
    assert [(p["a"], p["b"]) for p in result["pairs"]] == [("one", "two"), ("one", "three"), ("two", "three")]
    first = result["pairs"][0]
    assert first["snr_db"] is None and first["max_abs"] == 0 and first["rms"] == 0.0


def test_the_shorter_decode_sets_the_length() -> None:
    class Short(Constant):
        def decode_frames(self, frames: list[bytes | None]) -> bytes:
            return super().decode_frames(frames)[:100]

    [pair] = compare_decoders(FRAMES, [Constant("one", 1), Short("short", 1)])["pairs"]
    assert pair["samples"] == 50


def test_one_decoder_is_an_error() -> None:
    with pytest.raises(ValueError, match="needs two decoders; found: one"):
        compare_decoders(FRAMES, [Constant("one", 1)])
    with pytest.raises(ValueError, match="found: none"):
        compare_decoders(FRAMES, [])


def test_the_real_pair_agrees_closely() -> None:
    cli, lib = h.real_cli(), h.libcodec2()
    frames: list[bytes | None] = list(cli.encode_pcm(tone(1.0)))
    frames[7] = None
    [pair] = compare_decoders(frames, [cli, lib])["pairs"]
    assert pair["samples"] == 50 * 160
    assert pair["snr_db"] is None or pair["snr_db"] > 10


# -- the CLI ----------------------------------------------------------------------------------------------------------


@pytest.fixture
def recording(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, str]:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    monkeypatch.delenv("M17BENCH_C2FX_CLI", raising=False)
    data = tmp_path / "data"
    return data, RecordingStore(data).write(make_stream(clean(20)), link="m17-m17", module="T").id


def test_cli_decoders_prints_one_line_per_pair(
    recording, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    data, rec_id = recording
    monkeypatch.setattr("m17bench.cli.codec.available", lambda cfg: [Constant("one", 100), Constant("two", 90)])
    assert main(["compare", rec_id, "--decoders", "--data", str(data)]) == 0
    [line] = capsys.readouterr().out.splitlines()
    assert line.startswith("one vs two: 6400 samples, max 10, RMS 10.0, SNR ")
    assert main(["compare", rec_id, "--decoders", "--data", str(data), "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert [d["name"] for d in result["decoders"]] == ["one", "two"] and len(result["pairs"]) == 1


def test_cli_decoders_needs_two(recording, capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    data, rec_id = recording
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"codec": {"c2fx_cli": str(h.fake_cli_dir(tmp_path)), "libcodec2": "off"}}))
    assert main(["--config", str(config), "compare", rec_id, "--decoders", "--data", str(data)]) == 2
    assert "needs two decoders; found: c2fx" in capsys.readouterr().err
    assert main(["compare", rec_id, "--data", str(data)]) == 2  # neither B nor --decoders
    assert main(["compare", rec_id, rec_id, "--decoders", "--data", str(data)]) == 2  # both
