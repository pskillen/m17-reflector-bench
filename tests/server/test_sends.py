"""Sends through the daemon and the API, to a loopback fake reflector on 127.0.0.1 and nowhere else.

After every test the fake's log is checked: a stream (``M17 ``) packet came only from a client whose last link packet
was ``CONN`` (never while it was linked ``LSTN``), and no packet-mode (``M17P``) datagram arrived at all.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import itertools
import json
import statistics
import time
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from loopback.fake_reflector import FakeReflector, Peer
from server._server_helpers import datagrams, wait_until, write_config

from m17bench.cli import build_parser
from m17bench.cli.serve import run_serve
from m17bench.protocol.packets import StreamPacket
from m17bench.server.runtime import read_daemon_json
from m17bench.store import ClipStore
from m17bench.tx import TxLimits

CLIP = "builtin:test_transmission"  # 52 frames
FAST = TxLimits(spacing_s=0.3, busy_quiet_s=0.2, busy_wait_s=0.6)


@pytest.fixture(autouse=True)
def no_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    monkeypatch.delenv("M17BENCH_C2FX_CLI", raising=False)


class TimedFake(FakeReflector):
    """The fake reflector, with the monotonic time each datagram arrived."""

    def __init__(self, **kw) -> None:
        super().__init__(ping_s=0.1, **kw)
        self.times: list[float] = []

    def _received(self, data: bytes, peer: Peer) -> None:
        self.times.append(time.monotonic())
        super()._received(data, peer)

    def streams(self) -> list[tuple[StreamPacket, Peer, float]]:
        return [
            (StreamPacket.parse(d), peer, t)
            for (d, peer), t in zip(self.received, self.times, strict=True)
            if d[:4] == b"M17 "
        ]


def assert_streams_only_while_conn(fake: FakeReflector) -> None:
    linked: dict[Peer, bytes] = {}
    for data, peer in fake.received:
        magic = data[:4]
        assert magic != b"M17P"
        if magic in (b"CONN", b"LSTN", b"DISC"):
            linked[peer] = magic
        elif magic == b"M17 ":
            assert linked.get(peer) == b"CONN", f"a stream packet from {peer} while it was {linked.get(peer)!r}"


class Bench:
    def __init__(self, fake: TimedFake, data: Path, base: str, token: str) -> None:
        self.fake, self.data, self.base, self.token = fake, data, base, token
        self.events: list[dict] = []

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(base_url=self.base, headers={"Authorization": f"Bearer {self.token}"}, timeout=5)

    def finished(self, send_id: str) -> dict | None:
        return next((e for e in self.events if e["type"] == "send_finished" and e["send"] == send_id), None)

    async def until_finished(self, send_id: str, timeout: float = 10.0) -> dict:
        await wait_until(lambda: self.finished(send_id) is not None, timeout)
        event = self.finished(send_id)
        assert event is not None
        return event


@contextlib.asynccontextmanager
async def serving(tmp_path: Path, *, limits: TxLimits = FAST, **link) -> AsyncIterator[tuple[Bench, httpx.AsyncClient]]:
    fake = TimedFake()
    host, port = await fake.start()
    data = tmp_path / "data"
    config = write_config(tmp_path / "config.json", data, host, port, **link)
    args = build_parser().parse_args(["--config", str(config), "serve", "--data", str(data), "--port", "0"])
    stop = asyncio.Event()
    task = asyncio.create_task(run_serve(args, stop=stop, out=io.StringIO(), tx_limits=limits))
    reader: asyncio.Task | None = None
    try:
        await wait_until(lambda: read_daemon_json(data) is not None or task.done())
        state = read_daemon_json(data)
        assert state is not None, task.result()
        bench = Bench(fake, data, f"http://127.0.0.1:{state['port']}", (data / "secret").read_text().strip())
        async with bench.client() as c:
            ready = asyncio.Event()

            async def read_events() -> None:
                async with c.stream("GET", "/api/events", timeout=None) as resp:
                    async for line in resp.aiter_lines():
                        if line.startswith(": subscribed"):
                            ready.set()
                        elif line.startswith("data: "):
                            bench.events.append(json.loads(line[6:]))

            reader = asyncio.create_task(read_events())
            await asyncio.wait_for(ready.wait(), 5)
            yield bench, c
    finally:
        if reader is not None:
            reader.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await reader
        stop.set()
        await task
        await fake.stop()
    assert_streams_only_while_conn(fake)


async def link_is(c: httpx.AsyncClient, mode: str) -> dict:
    async def check() -> dict | None:
        [link] = (await c.get("/api/links")).json()
        ok = link["state"] == "linked" and link["status"]["mode"] == mode and link["status"]["designation"]
        return link if ok else None

    for _ in range(250):
        link = await check()
        if link:
            return link
        await asyncio.sleep(0.02)
    raise AssertionError(f"the link did not reach mode {mode}")


async def armed(c: httpx.AsyncClient) -> None:
    assert (await c.post("/api/tx/arm", json={"minutes": 5})).status_code == 200
    await link_is(c, "talk")


def run(body) -> None:
    asyncio.run(body)


def test_a_disarmed_send_is_refused_and_nothing_is_sent(tmp_path: Path) -> None:
    async def body() -> None:
        async with serving(tmp_path) as (bench, c):
            await link_is(c, "listen")
            r = await c.post("/api/sends", json={"clip": CLIP})
            assert r.status_code == 409 and r.json()["refusal"] == "disarmed" and r.json()["error"]
            assert not [e for e in bench.events if e["type"].startswith("send_")]
            assert (await c.post("/api/sends", json={"clip": "builtin:nope"})).status_code == 400
            assert (await c.post("/api/sends", json={"clip": CLIP, "link": "nope"})).status_code == 404
            assert (await c.post("/api/sends", json={"clip": CLIP, "repeat": 0})).status_code == 400
            assert (await c.post("/api/sends", json={"clip": CLIP, "meta_text": "x" * 53})).status_code == 400
            r = await c.post("/api/sends", json={"clip": CLIP, "repeat": 2, "gap_s": 0.1})
            assert r.status_code == 409 and r.json()["refusal"] == "too_soon"
        assert {d[:4] for d, _ in bench.fake.received} <= {b"LSTN", b"PONG", b"DISC"}

    run(body())


def test_an_armed_send_reaches_the_reflector_whole_and_is_recorded(tmp_path: Path) -> None:
    async def body() -> None:
        async with serving(tmp_path) as (bench, c):
            await armed(c)
            r = await c.post("/api/sends", json={"clip": CLIP, "meta_text": "TEST AB1CD"})
            assert r.status_code == 202
            info = r.json()
            assert info["frames"] == 52 and info["passes"] == 1 and info["origin"] == "api"
            assert info["src"] == "N0CALL" and info["dst"] == "M17-TST T" and info["link"] == "m17-tst"
            done = await bench.until_finished(info["send"])
            assert done["outcome"] == "done" and done["origin"] == "api" and done["refusal"] is None
            [rec_id] = done["recordings"]

            sent = bench.fake.streams()
            assert len(sent) == 52
            conn_peer = [peer for d, peer in bench.fake.received if d[:4] == b"CONN"][-1]
            assert {peer for _, peer, _ in sent} == {conn_peer}
            assert [p.frame_number for p, _, _ in sent] == list(range(52))
            assert [p.last for p, _, _ in sent] == [False] * 51 + [True]
            assert all(p.crc_ok and p.lsd.dst_call == "M17-TST T" and p.lsd.src_call == "N0CALL" for p, _, _ in sent)
            gaps = [(b - a) * 1000 for (_, _, a), (_, _, b) in itertools.pairwise(sent)]
            assert 30 <= statistics.median(gaps) <= 50, gaps

            rec = (await c.get(f"/api/recordings/{rec_id}")).json()
            assert rec["card"]["sent_by"] == info["send"] and rec["card"]["self"] is True
            assert rec["report"]["sent_by"] == info["send"] and rec["report"]["frames"]["ok"] == 52
            assert rec["report"]["meta"] == {"kind": "text", "text": "TEST AB1CD"}
            types = [e["type"] for e in bench.events]
            assert "stream_close" not in types
            assert any(e["type"] == "recording_changed" and e["id"] == rec_id for e in bench.events)
            assert types.index("send_started") < types.index("send_finished")
            recent = (await c.get("/api/status")).json()["tx"]["recent"]
            assert recent[0]["send"] == info["send"] and recent[0]["outcome"] == "done"
            assert recent[0]["recordings"] == [rec_id]

    run(body())


def test_stop_mid_send_ends_with_the_end_bit(tmp_path: Path) -> None:
    async def body() -> None:
        async with serving(tmp_path) as (bench, c):
            await armed(c)
            info = (await c.post("/api/sends", json={"clip": CLIP})).json()
            await wait_until(lambda: len(bench.fake.streams()) >= 8)
            r = await c.post("/api/sends", json={"clip": CLIP})
            assert r.status_code == 409 and r.json()["refusal"] == "busy_sending"
            assert (await c.post("/api/tx/stop")).status_code == 200
            done = await bench.until_finished(info["send"])
            assert done["outcome"] == "stopped"
            sent = bench.fake.streams()
            assert 8 <= len(sent) < 52
            assert sent[-1][0].last and not any(p.last for p, _, _ in sent[:-1])
            [rec_id] = done["recordings"]
            report = (await c.get(f"/api/recordings/{rec_id}/report")).json()
            assert report["frames"]["ok"] == len(sent) and report["ended_by"] == "end_bit"
            assert (await c.get("/api/status")).json()["tx"]["armed"] is True

    run(body())


def test_repeat_sends_each_pass_gap_apart(tmp_path: Path) -> None:
    async def body() -> None:
        async with serving(tmp_path) as (bench, c):
            await armed(c)
            payload_clip = (tmp_path / "short.bin").resolve()
            payload_clip.write_bytes(bytes(range(16)) * 5)
            clip = ClipStore(bench.data).add_file(payload_clip, encoder=None)
            info = (await c.post("/api/sends", json={"clip": clip.id, "repeat": 2, "gap_s": 0.4})).json()
            done = await bench.until_finished(info["send"])
            assert done["outcome"] == "done" and len(done["recordings"]) == 2
            sent = bench.fake.streams()
            assert len(sent) == 10 and len({p.sid for p, _, _ in sent}) == 2
            assert sent[5][2] - sent[4][2] >= 0.35

    run(body())


def test_a_busy_module_is_refused_after_the_wait(tmp_path: Path) -> None:
    async def body() -> None:
        async with serving(tmp_path) as (bench, c):
            await armed(c)
            talking = asyncio.create_task(bench.fake.send_to_clients("T", datagrams(0x0BB0), 0.04))
            await wait_until(lambda: _busy(bench))
            r = await c.post("/api/sends", json={"clip": CLIP})
            assert r.status_code == 202
            done = await bench.until_finished(r.json()["send"])
            assert done["outcome"] == "refused" and done["refusal"] == "module_busy" and done["recordings"] == []
            assert bench.fake.streams() == []
            talking.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await talking

    run(body())


def _busy(bench: Bench) -> bool:
    return any(e["type"] == "stream_open" for e in bench.events)


def test_disarm_mid_send_stops_it_and_the_link_listens_again(tmp_path: Path) -> None:
    async def body() -> None:
        async with serving(tmp_path) as (bench, c):
            await armed(c)
            info = (await c.post("/api/sends", json={"clip": CLIP})).json()
            await wait_until(lambda: len(bench.fake.streams()) >= 5)
            assert (await c.post("/api/tx/disarm")).status_code == 200
            done = await bench.until_finished(info["send"])
            assert done["outcome"] == "stopped"
            sent = bench.fake.streams()
            assert len(sent) < 52 and sent[-1][0].last
            await link_is(c, "listen")
            assert (await c.get("/api/status")).json()["tx"]["state"] == "disarmed"

    run(body())


SLOW = TxLimits(spacing_s=0.3, busy_quiet_s=0.2, busy_wait_s=6.0)


async def _queue_behind_a_talker(bench: Bench, c: httpx.AsyncClient) -> tuple[asyncio.Task, str]:
    """Someone else is talking on the module (about 3 s); a send is queued behind it and is waiting for it."""
    await armed(c)
    talking = asyncio.create_task(bench.fake.send_to_clients("T", datagrams(0x0BB0), 0.04))
    await wait_until(lambda: _busy(bench))
    r = await c.post("/api/sends", json={"clip": CLIP})
    assert r.status_code == 202
    await wait_until(lambda: any(e.get("state") == "waiting_for_module" for e in bench.events))
    assert (await c.get("/api/status")).json()["tx"]["state"] == "waiting_for_module"
    return talking, r.json()["send"]


def test_stop_cancels_a_send_waiting_for_the_module(tmp_path: Path) -> None:
    async def body() -> None:
        async with serving(tmp_path, limits=SLOW) as (bench, c):
            talking, send = await _queue_behind_a_talker(bench, c)
            assert (await c.post("/api/tx/stop")).status_code == 200
            done = await bench.until_finished(send, timeout=2.0)
            assert done["outcome"] == "stopped" and done["recordings"] == []
            await talking  # the module goes quiet; the cancelled send must not wake up and go out
            await asyncio.sleep(0.8)
            assert bench.fake.streams() == []
            tx = (await c.get("/api/status")).json()["tx"]
            assert tx["state"] == "armed" and tx["armed"] is True

    run(body())


def test_disarm_cancels_a_send_waiting_for_the_module(tmp_path: Path) -> None:
    async def body() -> None:
        async with serving(tmp_path, limits=SLOW) as (bench, c):
            talking, send = await _queue_behind_a_talker(bench, c)
            assert (await c.post("/api/tx/disarm")).status_code == 200
            done = await bench.until_finished(send, timeout=2.0)
            assert done["outcome"] in ("stopped", "refused") and done["recordings"] == []
            await talking
            await asyncio.sleep(0.8)
            assert bench.fake.streams() == []

    run(body())
