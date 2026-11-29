"""The capture and offline commands. Capture runs against the loopback fake reflector; data stays under tmp_path."""

from __future__ import annotations

import asyncio
import io
import json
import os
from pathlib import Path

import pytest
from streams._streams_helpers import clean, make_stream, packet

from m17bench.cli import build_parser, main
from m17bench.cli.capture import run_capture
from m17bench.protocol.address import encode_callsign
from m17bench.protocol.lsd import VOICE_3200, Lsd
from m17bench.store import RecordingStore

STRANGER = Lsd(dst=0xFFFFFFFFFFFF, src=encode_callsign("AB1CD"), type=VOICE_3200, meta=bytes(14))


@pytest.fixture(autouse=True)
def no_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Never read the real config or data dir."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))


def datagrams(sid: int, lsd=None) -> list[bytes]:
    kw = {"sid": sid} if lsd is None else {"sid": sid, "lsd": lsd}
    frames = [packet(i if i < 77 else i | 0x8000, **kw) for i in range(78)]
    return [p.to_bytes() for p in frames] + [packet(0x8000, **kw).to_bytes()]


async def wait_until(predicate, timeout: float = 5.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError("condition not met in time")
        await asyncio.sleep(0.02)


def capture(fake, data: Path, *extra: str, send=None, wait_for: int = 1, json_out: bool = False):
    """Run ``capture`` against ``fake`` until ``wait_for`` recordings exist (after ``send``), then stop it."""
    out = io.StringIO()

    async def body() -> int:
        host, port = await fake.start()
        argv = ["--config", str(data / "none.json"), "capture", "--host", host, "--port", str(port), "--module", "T"]
        argv += ["--callsign", "N0CALL", "--data", str(data), *extra] + (["--json"] if json_out else [])
        stop = asyncio.Event()
        task = asyncio.create_task(run_capture(build_parser().parse_args(argv), stop=stop, out=out))
        await wait_until(lambda: fake.clients)
        if send is not None:
            await send(fake)
        store = RecordingStore(data)
        await wait_until(lambda: len(store.list()) >= wait_for)
        await asyncio.sleep(0.3)
        stop.set()
        code = await task
        await fake.stop()
        return code

    return asyncio.run(body()), out.getvalue()


def test_capture_writes_one_whole_recording_and_sends_only_control(fake_reflector, tmp_path: Path) -> None:
    fake = fake_reflector()
    data = tmp_path / "data"

    async def send(f):
        await f.send_to_clients("T", datagrams(0xAC2B))

    code, out = capture(fake, data, send=send, json_out=True)
    assert code == 0
    [card] = RecordingStore(data).list()
    assert card["whole"] is True and card["frames"] == 78 and card["module"] == "T" and card["self"] is True
    assert card["timing"] == "measured"
    report = RecordingStore(data).get(card["id"]).report
    assert report["frames"]["last_fn"] == 77 and report["frames"]["trailer"] == 1
    events = [json.loads(line) for line in out.splitlines()]
    assert {e["event"] for e in events} == {"link", "recording"}
    assert [e["report"]["id"] for e in events if e["event"] == "recording"] == [card["id"]]
    assert {data[:4] for data, _ in fake.received} <= {b"LSTN", b"PONG", b"DISC"}
    assert fake.count(b"LSTN") >= 1 and fake.count(b"DISC") >= 1
    if os.environ.get("M17BENCH_C2FX_CLI"):
        assert report["files"]["wav"]["c2fx"] == "audio.c2fx.wav"
        assert report["decoders"]["c2fx"]["file"] == "audio.c2fx.wav"
        assert (RecordingStore(data).path_of(card["id"]) / "audio.c2fx.wav").is_file()


def test_capture_without_a_decoder_still_records(
    fake_reflector, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("M17BENCH_C2FX_CLI", raising=False)
    data = tmp_path / "data"
    data.mkdir()
    (data / "none.json").write_text(json.dumps({"codec": {"c2fx_cli": None, "libcodec2": "off"}}), encoding="utf-8")

    async def send(f):
        await f.send_to_clients("T", datagrams(0xAC2B))

    code, _ = capture(fake_reflector(), data, send=send)
    assert code == 0
    [card] = RecordingStore(data).list()
    report = RecordingStore(data).get(card["id"]).report
    assert report["files"]["wav"] == {} and report["decoders"] == {}
    assert capsys.readouterr().err.count("no decoder found") == 1


def test_only_sources_skips_a_stranger(fake_reflector, tmp_path: Path) -> None:
    data = tmp_path / "data"

    async def send(f):
        await f.send_to_clients("T", datagrams(0x1111, STRANGER))
        await f.send_to_clients("T", datagrams(0x2222))

    code, out = capture(fake_reflector(), data, "--only-sources", "n0call", send=send)
    assert code == 0
    [card] = RecordingStore(data).list()
    assert card["src"] == "N0CALL" and card["id"].endswith("-T-2222")
    assert "N0CALL → BROADCAST  78 frames  whole" in out


def test_capture_no_lstn_fallback_exits_2_when_refused(
    fake_reflector, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = fake_reflector(accept_lstn=False)
    data = tmp_path / "data"

    async def body() -> int:
        host, port = await fake.start()
        argv = ["--config", str(data / "none.json"), "capture", "--host", host, "--port", str(port), "--module", "T"]
        argv += ["--callsign", "N0CALL", "--data", str(data), "--no-lstn-fallback"]
        code = await asyncio.wait_for(run_capture(build_parser().parse_args(argv), out=io.StringIO()), 10)
        await fake.stop()
        return code

    assert asyncio.run(body()) == 2
    assert fake.count(b"CONN") == 0
    assert "refused a listen-only link to module T" in capsys.readouterr().err


def test_capture_without_callsign_exits_2(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code = main(["--config", str(tmp_path / "none.json"), "capture", "--host", "127.0.0.1", "--module", "T"])
    assert code == 2
    assert "set a callsign: --callsign or operator_callsign in config" in capsys.readouterr().err


def write(data: Path, items) -> str:
    return RecordingStore(data).write(make_stream(items), link="m17-m17", module="T").id


def test_report_json_and_exit_codes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    data = tmp_path / "data"
    whole = write(data, clean(78))
    gapped = write(data, [(p, t + 60_000) for p, t in clean(78) if p.frame_number != 12])

    assert main(["report", whole, "--data", str(data), "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["schema"] == 1 and report["id"] == whole

    assert main(["report", gapped, "--data", str(data)]) == 1
    words = capsys.readouterr().out
    assert "not whole" in words and "1 frame missing: 12" in words

    folder = RecordingStore(data).get(whole).path
    assert main(["report", str(folder)]) == 0
    assert main(["report", "20990101T000000.000Z-T-0000", "--data", str(data)]) == 2


def test_import_then_ls(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    data = tmp_path / "data"
    src = tmp_path / "in" / "20261129T154532.086793Z-ac2b.m17s"
    src.parent.mkdir()
    src.write_text("\n".join(p.to_bytes().hex() for p, _ in clean(78)) + "\nzz\n")

    assert main(["import", str(src), "--module", "t", "--data", str(data), "--json"]) == 0
    [event] = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert event["event"] == "recording" and event["report"]["import"]["bad_lines"] == 1

    assert main(["recordings", "ls", "--data", str(data), "--json"]) == 0
    [card] = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert card["id"] == "20261129T154532.086Z-T-ac2b" and card["timing"] == "synthetic"
    assert card["imported_from"] == src.name


def test_label_show_rm(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    data = tmp_path / "data"
    rec = write(data, clean(78))
    assert main(["recordings", "label", rec, "--label", "x", "--tag", "a", "--tag", "b", "--data", str(data)]) == 0
    capsys.readouterr()
    assert main(["recordings", "show", rec, "--data", str(data), "--json"]) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["card"]["label"] == "x" and shown["card"]["tags"] == ["a", "b"] and shown["report"]["id"] == rec
    assert main(["recordings", "ls", "--issues", "--data", str(data)]) == 0
    assert capsys.readouterr().out == ""
    assert main(["recordings", "rm", rec, "--data", str(data)]) == 2
    assert main(["recordings", "rm", rec, "--yes", "--data", str(data)]) == 0
    assert RecordingStore(data).list() == []
