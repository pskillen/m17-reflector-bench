"""``send`` against a daemon on 127.0.0.1 port 0 and a loopback fake reflector (the only place anything is sent)."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
from cli._daemon_helpers import RunningDaemon, until

from m17bench.cli import main
from m17bench.cli._common import EXIT_OK, EXIT_REFUSED
from m17bench.store import ClipStore
from m17bench.tx import TxLimits

FAST = TxLimits(spacing_s=0.3, busy_quiet_s=0.2, busy_wait_s=2.0)


@pytest.fixture(autouse=True)
def no_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    monkeypatch.delenv("M17BENCH_C2FX_CLI", raising=False)


def _stream_peers_were_conn(bench: RunningDaemon) -> bool:
    linked: dict = {}
    for data, peer in bench.fake.received:
        if data[:4] in (b"CONN", b"LSTN", b"DISC"):
            linked[peer] = data[:4]
        elif data[:4] == b"M17P" or (data[:4] == b"M17 " and linked.get(peer) != b"CONN"):
            return False
    return True


def test_send_wait_json_prints_the_self_recording(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    bench = RunningDaemon(tmp_path, fake={"ping_s": 0.1}, tx_limits=FAST).start()
    try:
        until(lambda: bench.fake.pings_sent > 0)
        assert main(bench.argv("arm", "--minutes", "2")) == EXIT_OK
        until(lambda: any(kind == "CONN" for kind, _, _ in bench.fake.clients.values()))
        capsys.readouterr()
        code = main(bench.argv("send", "builtin:test_transmission", "--meta", "CLI TEST", "--wait", "--json"))
        out, err = capsys.readouterr()
        assert code == EXIT_OK, err
        report = json.loads(out)
        assert report["self"] is True and report["sent_by"].startswith("snd-")
        assert report["src"] == "N0CALL" and report["dst"] == "M17-TST T" and report["frames"]["ok"] == 52
        assert report["meta"]["text"] == "CLI TEST"
        assert bench.fake.count(b"M17 ") == 52

        time.sleep(0.4)  # the 0.3 s spacing
        code = main(bench.argv("send", "builtin:test_transmission", "--dst", "AB1CD", "--json"))
        info = json.loads(capsys.readouterr().out)
        assert code == EXIT_OK and info["dst"] == "AB1CD" and info["frames"] == 52
        until(lambda: bench.fake.count(b"M17 ") == 104, timeout=10)
    finally:
        bench.stop()
    assert _stream_peers_were_conn(bench)


def test_a_refused_send_exits_3_with_the_code(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    bench = RunningDaemon(tmp_path, tx_limits=FAST).start()
    try:
        clip_file = tmp_path / "two.bin"
        clip_file.write_bytes(bytes(32))
        capsys.readouterr()
        assert main(bench.argv("send", str(clip_file), "--wait")) == EXIT_REFUSED
        assert capsys.readouterr().err.startswith("m17bench: refused (disarmed): ")
        assert [c["source"] for c in ClipStore(bench.data).list() if c["kind"] == "payload"] == ["two.bin"]
        assert main(bench.argv("send", "builtin:tone", "--json")) == EXIT_REFUSED
        assert json.loads(capsys.readouterr().out)["refusal"] == "disarmed"
        assert main(bench.argv("send", "missing.wav")) == 2
        assert "no such file" in capsys.readouterr().err
    finally:
        bench.stop()
    assert {d[:4] for d, _ in bench.fake.received}.isdisjoint({b"M17 ", b"M17P"})
