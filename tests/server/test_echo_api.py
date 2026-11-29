"""Delayed echo through the daemon and the API, replaying to a loopback fake reflector on 127.0.0.1 and nowhere else.

The ``serving`` harness from ``test_sends`` checks after every test that stream packets came only while linked CONN.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest
from server._server_helpers import wait_until
from server.test_sends import Bench, armed, link_is, serving
from streams._streams_helpers import payload

from m17bench.config import load_config
from m17bench.daemon import Daemon
from m17bench.protocol.address import encode_callsign
from m17bench.protocol.lsd import VOICE_3200, Lsd, encode_meta_text
from m17bench.protocol.packets import FN_LAST, StreamPacket


@pytest.fixture(autouse=True)
def no_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    monkeypatch.delenv("M17BENCH_C2FX_CLI", raising=False)


def talk(sid: int, src: str = "N0CALL", frames: int = 30, salt: int = 0) -> list[bytes]:
    """A ``frames``-long stream from ``src``, the last frame with the end bit."""
    lsd = Lsd(dst=0xFFFFFFFFFFFF, src=encode_callsign(src), type=VOICE_3200, meta=bytes(14))
    return [
        StreamPacket.build(sid, lsd, i | (FN_LAST if i == frames - 1 else 0), payload(i, salt)).to_bytes()
        for i in range(frames)
    ]


def echoes(bench: Bench, phase: str | None = None) -> list[dict]:
    return [e for e in bench.events if e["type"] == "echo" and (phase is None or e["phase"] == phase)]


def from_bench(bench: Bench) -> list[bytes]:
    return [d for d, _ in bench.fake.received if d[:4] == b"M17 "]


async def echo_on(c: httpx.AsyncClient, **settings) -> dict:
    r = await c.put("/api/echo", json={"enabled": True, "delay_s": 0.5, **settings})
    assert r.status_code == 200, r.text
    return r.json()


def run(body) -> None:
    asyncio.run(body)


def test_echo_replays_the_operators_stream_and_skips_its_own(tmp_path: Path) -> None:
    async def body() -> None:
        async with serving(tmp_path) as (bench, c):
            await armed(c)
            status = await echo_on(c)
            assert status["enabled"] is True and status["sources"] == [] and status["state"] == "idle"
            original = talk(0x1111)
            await bench.fake.send_to_clients("T", original)
            await wait_until(lambda: echoes(bench, "sent"), 10)
            phases = [e["phase"] for e in echoes(bench)]
            assert phases == ["waiting", "replaying", "sent"]
            waiting = echoes(bench, "waiting")[0]
            assert waiting["src"] == "N0CALL" and waiting["sid"] == "1111" and waiting["link"] == "m17-tst"
            replaying = echoes(bench, "replaying")[0]
            started = next(e for e in bench.events if e["type"] == "send_started")
            assert started["origin"] == "echo" and started["send"] == replaying["send"]
            close = next(e for e in bench.events if e["type"] == "stream_close")
            assert bench.events.index(close) < bench.events.index(waiting)

            sent = [StreamPacket.parse(d) for d in from_bench(bench)]
            assert len(sent) == 30
            assert [p.payload for p in sent] == [StreamPacket.parse(d).payload for d in original]
            assert all(p.lsd.src_call == "N0CALL" for p in sent)
            assert {p.lsd.meta for p in sent} == set(encode_meta_text("ECHO N0CALL"))
            echo = (await c.get("/api/status")).json()["echo"]
            assert echo["state"] == "idle" and echo["recent"][0]["phase"] == "sent"

            # The reflector plays our echo back to us, under its own stream id and then under a new one: ours.
            await bench.fake.send_to_clients("T", from_bench(bench))
            await wait_until(lambda: len(echoes(bench, "skipped")) == 1, 5)
            resid = [StreamPacket.parse(d) for d in from_bench(bench)]
            again = [StreamPacket.build(0x2222, p.lsd, p.fn, p.payload).to_bytes() for p in resid]
            await bench.fake.send_to_clients("T", again)
            await wait_until(lambda: len(echoes(bench, "skipped")) == 2, 5)
            assert [e["reason"] for e in echoes(bench, "skipped")] == ["ours", "ours"]
            await asyncio.sleep(0.8)
            assert len(from_bench(bench)) == 30 and len(echoes(bench, "replaying")) == 1

    run(body())


def test_other_sources_are_not_echoed_and_a_newer_close_replaces(tmp_path: Path) -> None:
    async def body() -> None:
        async with serving(tmp_path) as (bench, c):
            await armed(c)
            await echo_on(c)
            await bench.fake.send_to_clients("T", talk(0x3333, "AB1CD"))
            await wait_until(lambda: echoes(bench, "skipped"), 5)
            assert echoes(bench, "skipped")[0]["reason"] == "not_allowed"

            await echo_on(c, delay_s=3.0, sources=["N0CALL", "AB1CD"])
            await bench.fake.send_to_clients("T", talk(0x4444, "AB1CD", salt=1))
            await wait_until(lambda: echoes(bench, "waiting"), 5)
            await bench.fake.send_to_clients("T", talk(0x5555, "N0CALL", salt=2))
            await wait_until(lambda: echoes(bench, "sent"), 10)
            [replaced] = echoes(bench, "replaced")
            assert replaced["sid"] == "4444" and replaced["src"] == "AB1CD"
            assert [e["sid"] for e in echoes(bench, "replaying")] == ["5555"]
            sent = [StreamPacket.parse(d) for d in from_bench(bench)]
            assert len(sent) == 30 and sent[0].payload == payload(0, 2)

    run(body())


def test_disarmed_echo_is_refused_and_sends_nothing(tmp_path: Path) -> None:
    async def body() -> None:
        async with serving(tmp_path) as (bench, c):
            await link_is(c, "listen")
            await echo_on(c)
            await bench.fake.send_to_clients("T", talk(0x6666))
            await wait_until(lambda: echoes(bench, "refused"), 5)
            [refused] = echoes(bench, "refused")
            assert refused["reason"] == "disarmed" and refused["src"] == "N0CALL"
            assert (await c.get("/api/status")).json()["tx"]["state"] == "disarmed"
        assert from_bench(bench) == []

    run(body())


def test_settings_are_checked_and_saved_but_echo_starts_off(tmp_path: Path) -> None:
    async def body() -> None:
        async with serving(tmp_path) as (bench, c):
            for bad in (
                {"sources": ["*"]},
                {"delay_s": 0.1},
                {"max_s": 99},
                {"meta": "raw"},
                {"target": "nope"},
                {"enabled": None},
                {"colour": "red"},
            ):
                r = await c.put("/api/echo", json=bad)
                assert r.status_code == 400 and r.json()["error"], bad
            r = await c.put(
                "/api/echo", json={"enabled": True, "delay_s": 3, "max_s": 10, "meta": "keep", "target": "m17-tst"}
            )
            assert r.status_code == 200
            assert r.json()["target"] == "m17-tst" and r.json()["meta"] == "keep"
            assert (await c.put("/api/echo", json={"target": None})).json()["target"] is None
            assert (await c.get("/api/status")).json()["echo"]["enabled"] is True
        saved = json.loads((tmp_path / "config.json").read_text())["echo"]
        assert saved == {"delay_s": 3, "sources": [], "max_s": 10, "target": None, "meta": "keep"}
        daemon = Daemon(load_config(tmp_path / "config.json"), data_dir=bench.data, decoders=[])
        status = daemon.status()["echo"]
        assert status["enabled"] is False and status["delay_s"] == 3 and status["meta"] == "keep"

    run(body())
