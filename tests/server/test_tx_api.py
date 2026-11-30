"""Arming through the daemon and the API: talk mode on the links, refusals as 409, expiry. Nothing is sent but
control packets: across this file the fake reflector never receives a stream (``M17 ``) or packet-mode (``M17P``)
datagram."""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from server._server_helpers import wait_until, write_config

from m17bench.cli import build_parser
from m17bench.cli.serve import run_serve
from m17bench.server.runtime import read_daemon_json
from m17bench.tx import REFUSAL_CODES


@pytest.fixture(autouse=True)
def no_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    monkeypatch.delenv("M17BENCH_C2FX_CLI", raising=False)


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class Bench:
    def __init__(self, fake, data: Path, config: Path, base: str, token: str) -> None:
        self.fake, self.data, self.config, self.base, self.token = fake, data, config, base, token

    def client(self, **kw) -> httpx.AsyncClient:
        headers = {"Authorization": f"Bearer {self.token}", **kw.pop("headers", {})}
        return httpx.AsyncClient(base_url=self.base, headers=headers, timeout=5, **kw)


@contextlib.asynccontextmanager
async def serving(
    fake, tmp_path: Path, *, clock: Clock | None = None, operator="N0CALL", **link
) -> AsyncIterator[Bench]:
    host, port = await fake.start()
    data = tmp_path / "data"
    config = write_config(tmp_path / "config.json", data, host, port, **link)
    raw = json.loads(config.read_text())
    if operator is None:
        raw.pop("operator_callsign")
    else:
        raw["operator_callsign"] = operator
    config.write_text(json.dumps(raw))
    args = build_parser().parse_args(["--config", str(config), "serve", "--data", str(data), "--port", "0"])
    stop = asyncio.Event()
    task = asyncio.create_task(run_serve(args, stop=stop, out=io.StringIO(), tx_clock=clock))
    try:
        await wait_until(lambda: read_daemon_json(data) is not None or task.done())
        state = read_daemon_json(data)
        assert state is not None, task.result()
        token = (data / "secret").read_text().strip()
        yield Bench(fake, data, config, f"http://127.0.0.1:{state['port']}", token)
    finally:
        stop.set()
        await task
        await fake.stop()
    magics = {d[:4] for d, _ in fake.received}
    assert not magics & {b"M17 ", b"M17P"}


async def mode_is(c: httpx.AsyncClient, mode: str) -> None:
    async def check() -> bool:
        [link] = (await c.get("/api/links")).json()
        return link["state"] == "linked" and link["status"]["mode"] == mode

    for _ in range(200):
        if await check():
            return
        await asyncio.sleep(0.02)
    raise AssertionError(f"the link did not reach mode {mode}")


def run(body) -> None:
    asyncio.run(body)


def test_arm_relinks_in_talk_mode_and_disarm_listens_again(fake_reflector, tmp_path: Path) -> None:
    async def body() -> None:
        async with serving(fake_reflector(), tmp_path) as bench, bench.client() as c:
            await mode_is(c, "listen")
            status = (await c.get("/api/status")).json()
            assert status["tx"]["state"] == "disarmed" and status["tx"]["armed"] is False
            assert status["links"][0]["status"]["peer_address"] == "127.0.0.1"

            r = await c.post("/api/tx/arm", json={"minutes": 5})
            assert r.status_code == 200 and r.json()["state"] == "armed" and r.json()["callsign"] == "N0CALL"
            assert set(r.json()) >= {"state", "armed", "armed_until_utc", "remaining_s", "callsign", "current"}
            await mode_is(c, "talk")
            magics = [d[:4] for d, _ in bench.fake.received if d[:4] in (b"LSTN", b"CONN")]
            assert magics[0] == b"LSTN" and b"CONN" in magics[1:]

            r = await c.post("/api/tx/stop")
            assert r.status_code == 200 and r.json()["state"] == "armed"
            r = await c.post("/api/tx/disarm")
            assert r.status_code == 200 and r.json()["state"] == "disarmed"
            await mode_is(c, "listen")
            assert (await c.post("/api/tx/arm", json={"minutes": 0})).status_code == 400
            assert (await c.post("/api/tx/arm", json={"nope": 1})).status_code == 400

    run(body())


def test_tx_state_events_follow_the_guard(fake_reflector, tmp_path: Path) -> None:
    async def body() -> None:
        async with serving(fake_reflector(), tmp_path) as bench, bench.client() as c:
            got: list[dict] = []
            ready = asyncio.Event()

            async def reader() -> None:
                async with c.stream("GET", "/api/events", params={"types": "tx_state"}, timeout=None) as resp:
                    async for line in resp.aiter_lines():
                        if line.startswith(": subscribed"):
                            ready.set()
                        elif line.startswith("data: "):
                            got.append(json.loads(line[6:]))

            task = asyncio.create_task(reader())
            await asyncio.wait_for(ready.wait(), 5)
            arm = (await c.post("/api/tx/arm")).json()
            await c.post("/api/tx/disarm")
            await wait_until(lambda: len(got) >= 2)
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
            assert [e["state"] for e in got[:2]] == ["armed", "disarmed"]
            assert set(got[0]) - {"type", "utc"} == set(arm)

    run(body())


@pytest.mark.parametrize(("operator", "code"), [(None, "no_callsign"), ("TEST", "bad_callsign")])
def test_arm_without_a_good_callsign_is_refused(fake_reflector, tmp_path: Path, operator, code) -> None:
    async def body() -> None:
        async with serving(fake_reflector(), tmp_path, operator=operator, enabled=False) as bench, bench.client() as c:
            r = await c.post("/api/tx/arm")
            assert r.status_code == 409 and r.json()["refusal"] == code and r.json()["error"]
            assert code in REFUSAL_CODES
            assert (await c.get("/api/status")).json()["tx"]["state"] == "disarmed"
            assert bench.fake.count(b"CONN") == 0

    run(body())


def test_arming_expires_and_the_links_listen_again(fake_reflector, tmp_path: Path) -> None:
    async def body() -> None:
        clock = Clock()
        async with serving(fake_reflector(), tmp_path, clock=clock) as bench, bench.client() as c:
            await mode_is(c, "listen")
            r = await c.post("/api/tx/arm", json={"minutes": 1})
            assert r.json()["remaining_s"] == 60.0
            await mode_is(c, "talk")
            clock.now += 61
            await mode_is(c, "listen")
            assert (await c.get("/api/status")).json()["tx"]["state"] == "disarmed"

    run(body())


def test_public_ok_is_saved_and_a_second_daemon_starts_disarmed(fake_reflector, tmp_path: Path) -> None:
    async def body() -> None:
        async with serving(fake_reflector(), tmp_path) as bench, bench.client() as c:
            r = await c.post("/api/tx/arm", json={"public_ok": ["reflector.example", "reflector.example"]})
            assert r.json()["public_ok"] == ["reflector.example"]
            await mode_is(c, "talk")
        saved = json.loads((tmp_path / "config.json").read_text())
        assert saved["tx"]["public_ok"] == ["reflector.example"]

        data = tmp_path / "data"
        args = build_parser().parse_args(
            ["--config", str(tmp_path / "config.json"), "serve", "--data", str(data), "--port", "0"]
        )
        fake = fake_reflector()
        _, port = await fake.start()
        saved["links"][0]["port"] = port
        (tmp_path / "config.json").write_text(json.dumps(saved))
        stop = asyncio.Event()
        task = asyncio.create_task(run_serve(args, stop=stop, out=io.StringIO()))
        try:
            await wait_until(lambda: read_daemon_json(data) is not None)
            state = read_daemon_json(data)
            token = (data / "secret").read_text().strip()
            headers = {"Authorization": f"Bearer {token}"}
            async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{state['port']}", headers=headers) as c:
                await mode_is(c, "listen")
                tx = (await c.get("/api/status")).json()["tx"]
                assert tx["state"] == "disarmed" and tx["public_ok"] == ["reflector.example"]
            assert fake.count(b"CONN") == 0
        finally:
            stop.set()
            await task
            await fake.stop()

    run(body())


def test_every_api_route_needs_the_token_and_cookie_writes_need_origin(fake_reflector, tmp_path: Path) -> None:
    """Walks the OpenAPI document, so a route added later cannot be left outside the middleware."""

    async def body() -> None:
        async with serving(fake_reflector(), tmp_path) as bench, bench.client() as authed:
            spec = (await authed.get("/api/openapi.json")).json()
            routes = [
                (method.upper(), path.replace("{", "").replace("}", ""))
                for path, item in spec["paths"].items()
                for method in item
                if method in ("get", "post", "put", "patch", "delete")
            ]
            assert len(routes) >= 25
            async with httpx.AsyncClient(base_url=bench.base) as anon:
                for method, path in routes:
                    r = await anon.request(method, path)
                    assert r.status_code == 401, (method, path)
                r = await anon.get("/", params={"t": bench.token})
                assert r.status_code == 200 and "m17bench" in anon.cookies
                for method, path in routes:
                    if method != "GET":
                        r = await anon.request(method, path)
                        assert r.status_code == 403, (method, path, r.status_code)
            assert bench.fake.count(b"M17 ") == 0

    run(body())


def test_a_cookie_paired_arm_needs_origin(fake_reflector, tmp_path: Path) -> None:
    async def body() -> None:
        async with serving(fake_reflector(), tmp_path) as bench, httpx.AsyncClient(base_url=bench.base) as anon:
            for path in ("/api/tx/arm", "/api/tx/disarm", "/api/tx/stop"):
                assert (await anon.post(path)).status_code == 401, path
            r = await anon.get("/", params={"t": bench.token})
            assert r.status_code == 200 and "m17bench" in anon.cookies
            r = await anon.post("/api/tx/arm")
            assert r.status_code == 403 and r.json() == {"error": "Origin must match Host"}
            for path in ("/api/tx/disarm", "/api/tx/stop"):
                assert (await anon.post(path)).status_code == 403
            assert bench.fake.count(b"CONN") == 0

    run(body())
