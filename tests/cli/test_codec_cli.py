"""``decoders``, ``decode``, ``compare`` and ``reanalyse``. Decoding uses a fake c2fx CLI, so it runs everywhere."""

from __future__ import annotations

import json
import wave
from pathlib import Path

import pytest
from codec._codec_helpers import fake_cli_dir
from streams._streams_helpers import clean, make_stream

from m17bench.cli import main
from m17bench.store import RecordingStore


@pytest.fixture(autouse=True)
def no_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    monkeypatch.delenv("M17BENCH_C2FX_CLI", raising=False)


@pytest.fixture
def cfg(tmp_path: Path) -> str:
    """A config naming the fake c2fx CLI, with libcodec2 off."""
    path = tmp_path / "config.json"
    build = fake_cli_dir(tmp_path)
    path.write_text(json.dumps({"codec": {"c2fx_cli": str(build), "libcodec2": "off"}}), encoding="utf-8")
    return str(path)


def write(data: Path) -> str:
    return RecordingStore(data).write(make_stream(clean(78)), link="m17-m17", module="T").id


def test_decoders_json_lists_both(cfg: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--config", cfg, "decoders", "--json"]) == 0
    entries = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [e["name"] for e in entries] == ["c2fx", "libcodec2"]
    assert [e["found"] for e in entries] == [True, False]


def test_decode_a_recording_writes_a_wav(cfg: str, tmp_path: Path) -> None:
    data = tmp_path / "data"
    rec_id = write(data)
    out = tmp_path / "out.wav"
    assert main(["--config", cfg, "decode", rec_id, "--data", str(data), "-o", str(out)]) == 0
    with wave.open(str(out), "rb") as w:
        assert w.getframerate() == 8000 and w.getnframes() == 78 * 2 * 160


def test_decode_unknown_decoder_exits_2(cfg: str, tmp_path: Path) -> None:
    data = tmp_path / "data"
    rec_id = write(data)
    assert main(["--config", cfg, "decode", rec_id, "--data", str(data), "--decoder", "libcodec2"]) == 2


def test_compare_self_flipped_bit_and_missing(cfg: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    data = tmp_path / "data"
    rec_id = write(data)
    folder = RecordingStore(data).path_of(rec_id)
    assert main(["compare", rec_id, str(folder), "--data", str(data), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["whole"] is True

    payload = bytearray((folder / "payload.c2").read_bytes())
    payload[100] ^= 0x04
    flipped = tmp_path / "flipped.bin"
    flipped.write_bytes(bytes(payload))
    assert main(["compare", rec_id, str(flipped), "--data", str(data), "--json"]) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["bit_errors"] == 1 and result["first_mismatch"] == 100 // 16

    assert main(["compare", rec_id, str(tmp_path / "nope.bin"), "--data", str(data)]) == 2


def test_compare_c2_file_and_trailers(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    data = tmp_path / "data"
    rec_id = write(data)
    c2 = RecordingStore(data).path_of(rec_id) / "payload.c2"
    assert main(["compare", str(c2), rec_id, "--data", str(data)]) == 0
    assert main(["compare", rec_id, str(c2), "--include-trailers", "--data", str(data), "--json"]) == 0
    result = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert result["expected"] == 79 and result["matched"] == 78


def test_reanalyse_keeps_the_previous_report(cfg: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    data = tmp_path / "data"
    rec_id = write(data)
    store = RecordingStore(data)
    store.label(rec_id, label="kept")
    folder = store.path_of(rec_id)
    before = json.loads((folder / "report.json").read_text())
    assert before["files"]["wav"] == {}

    assert main(["--config", cfg, "reanalyse", rec_id, "--data", str(data)]) == 0
    assert json.loads((folder / "report.prev.json").read_text()) == before
    after = store.get(rec_id)
    assert after.report["files"]["wav"] == {"c2fx": "audio.c2fx.wav"}
    assert (folder / "audio.c2fx.wav").is_file() and after.card["label"] == "kept"
    assert rec_id in capsys.readouterr().out

    assert main(["--config", cfg, "reanalyse", "--all", "--data", str(data)]) == 0
    assert main(["--config", cfg, "reanalyse", "20261129T154532.086Z-T-0000", "--data", str(data)]) == 2
