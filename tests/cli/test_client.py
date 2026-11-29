"""The CLI as an API client: ``status``, ``link``, ``capture on|off``, ``wait``, ``watch`` and the recordings
commands, against a daemon on 127.0.0.1 port 0 and a loopback fake reflector. Calls are made up."""

from __future__ import annotations

import io
import json
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest
from cli._daemon_helpers import RunningDaemon, until

from m17bench.cli import build_parser, main
from m17bench.cli import client as client_cli
from m17bench.cli.apiclient import ApiClient
from m17bench.protocol.address import encode_callsign
from m17bench.protocol.lsd import VOICE_3200, Lsd

STRANGER = Lsd(dst=0xFFFFFFFFFFFF, src=encode_callsign("AB1CD"), type=VOICE_3200, meta=bytes(14))


@pytest.fixture(autouse=True)
def no_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    monkeypatch.delenv("M17BENCH_C2FX_CLI", raising=False)


@pytest.fixture
def running_daemon(tmp_path: Path) -> Iterator[RunningDaemon]:
    bench = RunningDaemon(tmp_path).start()
    try:
        yield bench
    finally:
        bench.stop()


@pytest.fixture
def subscribed(monkeypatch: pytest.MonkeyPatch) -> threading.Event:
    """Set once any ``ApiClient.events`` subscription is registered with the daemon."""
    flag = threading.Event()
    original = ApiClient.events

    def events(self, types=None, *, read_timeout=None, on_subscribed=None):
        def hook() -> None:
            if on_subscribed is not None:
                on_subscribed()
            flag.set()

        return original(self, types, read_timeout=read_timeout, on_subscribed=hook)

    monkeypatch.setattr(ApiClient, "events", events)
    return flag


def run_json(capsys: pytest.CaptureFixture, argv: list[str]) -> tuple[int, list]:
    capsys.readouterr()
    code = main(argv)
    out = capsys.readouterr().out
    return code, [json.loads(line) for line in out.splitlines() if line.strip()]


def in_thread(func, *args) -> tuple[threading.Thread, list]:
    result: list = []
    thread = threading.Thread(target=lambda: result.append(func(*args)), daemon=True)
    thread.start()
    return thread, result


def test_status_shows_the_link_linked(running_daemon: RunningDaemon, capsys) -> None:
    code, [status] = run_json(capsys, running_daemon.argv("status", "--json"))
    assert code == 0
    [link] = status["links"]
    assert link["id"] == "m17-tst" and link["state"] == "linked" and link["capture"] is True
    assert main(running_daemon.argv("status")) == 0
    assert "m17-tst" in capsys.readouterr().out


def test_link_add_then_rm(running_daemon: RunningDaemon, capsys) -> None:
    port = str(running_daemon.fake_port)
    code, [link] = run_json(
        capsys, running_daemon.argv("link", "add", "--host", "127.0.0.1", "--port", port, "--module", "u", "--json")
    )
    assert code == 0 and link["id"] == "127.0.0.1-u" and link["module"] == "U" and link["capture"] is True
    code, [other] = run_json(
        capsys,
        running_daemon.argv(
            "link",
            "add",
            "--host",
            "127.0.0.1",
            "--port",
            port,
            "--module",
            "V",
            "--id",
            "spare",
            "--no-capture",
            "--json",
        ),
    )
    assert code == 0 and other["id"] == "spare" and other["capture"] is False
    _, [status] = run_json(capsys, running_daemon.argv("status", "--json"))
    assert [x["id"] for x in status["links"]] == ["m17-tst", "127.0.0.1-u", "spare"]

    code, [down] = run_json(capsys, running_daemon.argv("link", "down", "spare", "--json"))
    assert code == 0 and down["running"] is False and down["enabled"] is True
    assert run_json(capsys, running_daemon.argv("link", "rm", "spare", "--json")) == (0, [{"removed": "spare"}])
    assert main(running_daemon.argv("link", "rm", "127.0.0.1-u")) == 0
    _, [status] = run_json(capsys, running_daemon.argv("status", "--json"))
    assert [x["id"] for x in status["links"]] == ["m17-tst"]
    assert main(running_daemon.argv("link", "rm", "nope")) == 2
    assert "nope" in capsys.readouterr().err


def test_capture_off_then_a_stream_gives_no_recording(running_daemon: RunningDaemon, capsys) -> None:
    code, [link] = run_json(capsys, running_daemon.argv("capture", "off", "--json"))
    assert code == 0 and link["capture"] is False
    api = ApiClient.from_data_dir(running_daemon.data)
    closes: list[dict] = []
    ready = threading.Event()

    def collect() -> None:
        for event in api.events({"stream_close"}, read_timeout=5, on_subscribed=ready.set):
            closes.append(event)
            return

    thread, _ = in_thread(collect)
    assert ready.wait(5)
    running_daemon.send(0x1234)
    thread.join(5)
    assert closes and closes[0]["recorded"] is False
    assert run_json(capsys, running_daemon.argv("recordings", "ls", "--json")) == (0, [])
    code, [link] = run_json(capsys, running_daemon.argv("capture", "on", "--link", "m17-tst", "--json"))
    assert code == 0 and link["capture"] is True
    assert main(running_daemon.argv("capture", "on", "--host", "x")) == 2


def test_wait_returns_the_report_of_the_matching_stream(running_daemon: RunningDaemon, capsys, subscribed) -> None:
    argv = running_daemon.argv("wait", "--stream", "--from", "n0call", "--link", "m17-tst", "--timeout", "10", "--json")
    thread, result = in_thread(main, argv)
    assert subscribed.wait(5)
    running_daemon.send(0x5555, lsd=STRANGER)  # recorded, but from someone else
    running_daemon.send(0xAC2B)
    thread.join(10)
    assert result == [0]
    [report] = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.strip()]
    assert report["src"] == "N0CALL" and report["sid"] == "ac2b" and report["verdict"]["whole"] is True


def test_wait_times_out_with_exit_1(running_daemon: RunningDaemon, capsys) -> None:
    assert main(running_daemon.argv("wait", "--stream", "--timeout", "0.5")) == 1
    assert "no matching stream" in capsys.readouterr().err


def test_watch_prints_one_line_per_stream(running_daemon: RunningDaemon, subscribed) -> None:
    args = build_parser().parse_args(running_daemon.argv("watch", "--types", "stream_close"))
    out = io.StringIO()
    thread, result = in_thread(lambda: client_cli.cmd_watch(args, out=out))
    assert subscribed.wait(5)
    running_daemon.send(0x0001)
    running_daemon.send(0x0002)
    until(lambda: out.getvalue().count("\n") >= 2)
    running_daemon.stop()  # ends the event stream, so watch returns
    thread.join(5)
    assert result == [0]
    lines = [json.loads(line) for line in out.getvalue().splitlines()]
    assert [e["type"] for e in lines] == ["stream_close", "stream_close"]
    assert [e["sid"] for e in lines] == ["0001", "0002"]


def test_daemon_commands_without_a_daemon_exit_2(tmp_path: Path, capsys) -> None:
    for words in (["status"], ["link", "up", "x"], ["wait", "--stream"], ["watch"], ["capture", "off"]):
        assert main(["--config", str(tmp_path / "none.json"), *words, "--data", str(tmp_path / "d")]) == 2
        assert "the daemon is not running: start it with `m17bench serve`" in capsys.readouterr().err


def test_recordings_are_the_same_through_the_api_and_offline(
    running_daemon: RunningDaemon, capsys, subscribed, tmp_path: Path
) -> None:
    thread, _ = in_thread(main, running_daemon.argv("wait", "--stream", "--timeout", "10"))
    assert subscribed.wait(5)
    running_daemon.send(0xAC2B)
    thread.join(10)
    running_daemon.send(0x5555, lsd=STRANGER)
    until(lambda: len(list((running_daemon.data / "recordings").glob("*/*/*"))) == 2)
    capsys.readouterr()

    code, online = run_json(capsys, running_daemon.argv("recordings", "ls", "--json"))
    assert code == 0 and len(online) == 2
    rec_id = next(c["id"] for c in online if c["src"] == "N0CALL")
    code, [files] = run_json(capsys, running_daemon.argv("recordings", "files", rec_id, "--json"))
    assert code == 0 and files["files"][:2] == ["packets.ndjson", "payload.c2"] and "report.json" in files["files"]
    out = tmp_path / "copy.ndjson"
    assert main(running_daemon.argv("recordings", "files", rec_id, "--get", "packets.ndjson", "-o", str(out))) == 0
    assert len(out.read_text().splitlines()) == 79
    code, [report] = run_json(capsys, running_daemon.argv("recordings", "report", rec_id, "--json"))
    assert code == 0 and report["id"] == rec_id
    code, [card] = run_json(capsys, running_daemon.argv("recordings", "label", rec_id, "--label", "first", "--json"))
    assert code == 0 and card["label"] == "first"
    online = run_json(capsys, running_daemon.argv("recordings", "ls", "--json"))[1]
    online_files = run_json(capsys, running_daemon.argv("recordings", "files", rec_id, "--json"))[1]
    online_show = run_json(capsys, running_daemon.argv("recordings", "show", rec_id, "--json"))[1]

    running_daemon.stop()
    assert run_json(capsys, running_daemon.argv("recordings", "ls", "--json")) == (0, online)
    assert run_json(capsys, running_daemon.argv("recordings", "files", rec_id, "--json")) == (0, online_files)
    assert run_json(capsys, running_daemon.argv("recordings", "show", rec_id, "--json")) == (0, online_show)


def test_prune_through_the_api_and_offline(tmp_path: Path, capsys, subscribed) -> None:
    bench = RunningDaemon(tmp_path).start()
    try:
        thread, _ = in_thread(main, bench.argv("wait", "--stream", "--timeout", "10"))
        assert subscribed.wait(5)
        bench.send(0xAC2B)
        thread.join(10)
        code, [result] = run_json(capsys, bench.argv("recordings", "prune", "--dry-run", "--json"))
        assert code == 0 and result == {"removed": [], "dry_run": True}  # no limits set
    finally:
        bench.stop()
    raw = json.loads(bench.config.read_text())
    raw["capture"] = {"only_sources": [], "retention_days": 0, "max_gb": None}
    bench.config.write_text(json.dumps(raw))
    code, [result] = run_json(capsys, bench.argv("recordings", "prune", "--dry-run", "--json"))
    assert code == 0 and result["dry_run"] is True and len(result["removed"]) == 1
    assert len(run_json(capsys, bench.argv("recordings", "ls", "--json"))[1]) == 1
    code, [result] = run_json(capsys, bench.argv("recordings", "prune", "--json"))
    assert code == 0 and len(result["removed"]) == 1
    assert run_json(capsys, bench.argv("recordings", "ls", "--json")) == (0, [])


def test_a_tls_daemon_answers_the_client_over_https_verified_by_its_ca(tmp_path: Path) -> None:
    import httpx

    from m17bench.server.runtime import read_daemon_json

    bench = RunningDaemon(tmp_path, serve_args=("--tls",)).start()
    try:
        state = read_daemon_json(bench.data)
        assert state["tls"] is True and state["ca"] == str(bench.data / "tls" / "ca.pem")
        client = ApiClient.from_data_dir(bench.data)
        assert client.base.startswith("https://127.0.0.1:")
        assert client.get("/api/status")["links"][0]["id"] == "m17-tst"
        token = (bench.data / "secret").read_text().strip()
        with pytest.raises(httpx.HTTPError):  # no plain HTTP on the same port
            httpx.get(f"http://127.0.0.1:{state['port']}/api/status", headers={"Authorization": f"Bearer {token}"})
        with pytest.raises(httpx.ConnectError):  # the system trust store does not know the bench CA
            httpx.get(f"https://127.0.0.1:{state['port']}/api/status")
    finally:
        bench.stop()
