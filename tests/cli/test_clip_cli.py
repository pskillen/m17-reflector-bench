"""``clip add``, ``clip ls`` and ``clip preview``. Offline; the preview uses a fake c2fx CLI, or the real one."""

from __future__ import annotations

import json
import os
import wave
from pathlib import Path

import pytest
from codec._codec_helpers import fake_cli_dir
from streams._streams_helpers import clean, make_stream

from m17bench.cli import main
from m17bench.store import RecordingStore

REAL_C2FX = os.environ.get("M17BENCH_C2FX_CLI")


@pytest.fixture(autouse=True)
def no_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    monkeypatch.delenv("M17BENCH_C2FX_CLI", raising=False)


def config(tmp_path: Path, build: Path | str | None) -> str:
    path = tmp_path / "config.json"
    codec = {"c2fx_cli": str(build) if build else None, "libcodec2": "off"}
    path.write_text(json.dumps({"codec": codec}), encoding="utf-8")
    return str(path)


def test_add_c2_prints_id_and_ls_lists_it(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cfg, data = config(tmp_path, None), str(tmp_path / "data")
    c2 = tmp_path / "hello.c2"
    c2.write_bytes(bytes(range(8)) * 10)
    assert main(["--config", cfg, "clip", "add", str(c2), "--data", data]) == 0
    clip_id = capsys.readouterr().out.split()[0]
    assert len(clip_id) == 64
    assert main(["--config", cfg, "clip", "ls", "--json", "--data", data]) == 0
    cards = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [c["name"] for c in cards] == ["test_transmission", "ten_second_countdown", "tone", "sweep", "hello"]
    assert cards[-1]["id"] == clip_id and cards[-1]["frames"] == 5


def test_add_recording_with_gaps(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cfg, data = config(tmp_path, None), tmp_path / "data"
    items = clean(10)
    del items[3]
    rec_id = RecordingStore(data).write(make_stream(items), link="m17-m17", module="T").id
    args = ["--config", cfg, "clip", "add", f"rec:{rec_id}", "--gaps", "silence", "--json", "--data", str(data)]
    assert main(args) == 0
    card = json.loads(capsys.readouterr().out)
    assert card["kind"] == "recording" and card["frames"] == 10 and card["gaps"] == "silence"


def test_bad_file_exits_2_with_the_reason(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cfg = config(tmp_path, None)
    bad = tmp_path / "bad.bin"
    bad.write_bytes(bytes(17))
    assert main(["--config", cfg, "clip", "add", str(bad), "--data", str(tmp_path / "data")]) == 2
    assert "bad.bin: 17 bytes is not whole 16-byte voice payloads" in capsys.readouterr().err


def test_wav_without_encoder_exits_2(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cfg = config(tmp_path, None)
    wav = tmp_path / "a.wav"
    wav.write_bytes(b"RIFF")
    assert main(["--config", cfg, "clip", "add", str(wav), "--data", str(tmp_path / "data")]) == 2
    assert "no encoder" in capsys.readouterr().err


def test_preview_builtin_tone_writes_a_wav(tmp_path: Path) -> None:
    cfg = config(tmp_path, fake_cli_dir(tmp_path))
    out = tmp_path / "tone.wav"
    assert (
        main(["--config", cfg, "clip", "preview", "builtin:tone", "-o", str(out), "--data", str(tmp_path / "d")]) == 0
    )
    with wave.open(str(out), "rb") as w:
        assert w.getframerate() == 8000 and w.getnframes() == 150 * 160


def test_preview_with_the_real_decoder(tmp_path: Path) -> None:
    if not REAL_C2FX or not (Path(REAL_C2FX) / "c2fx_dec").is_file():
        pytest.skip("M17BENCH_C2FX_CLI not set")
    cfg = config(tmp_path, REAL_C2FX)
    out = tmp_path / "count.wav"
    args = ["--config", cfg, "clip", "preview", "builtin:ten_second_countdown", "-o", str(out), "--data", str(tmp_path)]
    assert main(args) == 0
    with wave.open(str(out), "rb") as w:
        assert w.getnframes() == 540 * 160


def test_preview_unknown_clip_exits_2(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cfg = config(tmp_path, fake_cli_dir(tmp_path))
    assert main(["--config", cfg, "clip", "preview", "deadbeef00", "--data", str(tmp_path / "d")]) == 2
    assert "no clip" in capsys.readouterr().err
