"""``arm``, ``disarm`` and ``stop`` against a daemon on 127.0.0.1 port 0 and a loopback fake reflector."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from cli._daemon_helpers import RunningDaemon, until

from m17bench.cli import main
from m17bench.cli._common import EXIT_OK, EXIT_REFUSED


@pytest.fixture(autouse=True)
def no_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    monkeypatch.delenv("M17BENCH_C2FX_CLI", raising=False)


def test_arm_disarm_and_stop(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    bench = RunningDaemon(tmp_path).start()
    try:
        capsys.readouterr()
        assert main(bench.argv("arm", "--minutes", "2", "--json")) == EXIT_OK
        state = json.loads(capsys.readouterr().out)
        assert state["state"] == "armed" and state["remaining_s"] == 120.0
        until(lambda: any(kind == "CONN" for kind, _, _ in bench.fake.clients.values()))
        assert main(bench.argv("stop")) == EXIT_OK
        assert capsys.readouterr().out.startswith("sending armed")
        assert main(bench.argv("disarm")) == EXIT_OK
        assert capsys.readouterr().out.strip() == "sending disarmed"
        until(lambda: any(kind == "LSTN" for kind, _, _ in bench.fake.clients.values()))
        assert main(bench.argv("arm", "--minutes", "0")) == 2
        assert "1 to 240" in capsys.readouterr().err
    finally:
        bench.stop()
    assert not {d[:4] for d, _ in bench.fake.received} & {b"M17 ", b"M17P"}


def test_arm_with_no_callsign_exits_3(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    bench = RunningDaemon(tmp_path, top={"operator_callsign": None}, linked=False).start()
    try:
        capsys.readouterr()
        assert main(bench.argv("arm")) == EXIT_REFUSED
        err = capsys.readouterr().err
        assert err.startswith("m17bench: refused (no_callsign): ")
        assert main(bench.argv("arm", "--json")) == EXIT_REFUSED
        out = json.loads(capsys.readouterr().out)
        assert out["refusal"] == "no_callsign" and out["error"]
    finally:
        bench.stop()
    assert bench.fake.count(b"CONN") == 0


def test_echo_on_off_and_set(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    bench = RunningDaemon(tmp_path).start()
    try:
        capsys.readouterr()
        assert main(bench.argv("echo")) == EXIT_OK
        assert capsys.readouterr().out.startswith("echo off  idle  delay 2 s")
        assert main(bench.argv("echo", "on", "--json")) == EXIT_OK
        assert json.loads(capsys.readouterr().out)["enabled"] is True
        assert main(bench.argv("echo", "set", "--delay", "3", "--sources", "ab1cd,N0CALL", "--meta", "keep")) == 0
        out = capsys.readouterr().out
        assert "delay 3 s" in out and "sources AB1CD, N0CALL" in out and "meta keep" in out
        assert main(bench.argv("echo", "set", "--sources", "*")) == 2
        assert "reflector listener" in capsys.readouterr().err
        assert main(bench.argv("echo", "set")) == 2
        assert main(bench.argv("echo", "off")) == EXIT_OK
        assert capsys.readouterr().out.startswith("echo off")
    finally:
        bench.stop()
    saved = json.loads(bench.config.read_text())["echo"]
    assert saved["delay_s"] == 3 and saved["sources"] == ["AB1CD", "N0CALL"] and "enabled" not in saved
    assert not {d[:4] for d, _ in bench.fake.received} & {b"M17 ", b"M17P"}
