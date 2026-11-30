"""Settings over HTTP: read them, change them by the config's rules, relink on a new callsign, refuse while armed.

Everything runs against the loopback fake reflector on 127.0.0.1 (``serving`` from ``test_sends``).
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
from pathlib import Path

import httpx
import pytest
from server._server_helpers import wait_until, write_config
from server.test_sends import FAST, Bench, armed, link_is, serving

from m17bench.config import load_config
from m17bench.daemon import Daemon, DaemonError
from m17bench.protocol.packets import Control, classify


@pytest.fixture(autouse=True)
def no_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    monkeypatch.delenv("M17BENCH_C2FX_CLI", raising=False)


def run(body) -> None:
    asyncio.run(body)


def saved(tmp_path: Path) -> dict:
    return json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))


def controls(bench: Bench, since: int = 0) -> list[Control]:
    return [p for d, _ in bench.fake.received[since:] if isinstance(p := classify(d), Control)]


async def put(c: httpx.AsyncClient, body: dict) -> httpx.Response:
    return await c.put("/api/settings", json=body)


def test_settings_are_read_with_the_fixed_limits_and_the_listener(tmp_path: Path) -> None:
    async def body() -> None:
        async with serving(tmp_path) as (_bench, c):
            r = await c.get("/api/settings")
            assert r.status_code == 200, r.text
            got = r.json()
            assert got["operator_callsign"] == "N0CALL" and got["link_suffix"] == "B"
            assert got["capture"] == {"only_sources": [], "retention_days": None, "max_gb": None}
            assert got["tx"] == {"arm_minutes": 30, "max_stream_s": 30, "public_ok": []}
            assert got["limits"] == dataclasses.asdict(FAST)
            http = got["http"]
            assert http["bind"] == "127.0.0.1" and http["tls"] is False and http["port"] == int(c.base_url.port)
            assert http["public_url"] is None and http["public_allow_transmit"] is False
            assert got["notes"] == []

    run(body())


def test_a_new_callsign_is_saved_and_relinks_under_it(tmp_path: Path) -> None:
    async def body() -> None:
        async with serving(tmp_path) as (bench, c):
            await link_is(c, "listen")
            before = len(bench.fake.received)
            r = await put(c, {"operator_callsign": "ab1cd", "link_suffix": "c"})
            assert r.status_code == 200, r.text
            assert r.json()["operator_callsign"] == "AB1CD" and r.json()["link_suffix"] == "C"
            raw = saved(tmp_path)
            assert raw["operator_callsign"] == "AB1CD" and raw["link_suffix"] == "C"

            def relinked() -> bool:
                return any(p.kind == "LSTN" for p in controls(bench, before))

            await wait_until(relinked)
            after = controls(bench, before)
            disc = next(i for i, p in enumerate(after) if p.kind == "DISC")
            lstn = next(i for i, p in enumerate(after) if p.kind == "LSTN")
            assert disc < lstn
            assert after[disc].callsign == "N0CALL  B"
            assert after[lstn].callsign == "AB1CD   C" and after[lstn].module == "T"
            link = await link_is(c, "listen")
            assert link["status"]["callsign"] == "AB1CD   C"
            assert (await c.get("/api/status")).json()["operator_callsign"] == "AB1CD"

    run(body())


@pytest.mark.parametrize(
    "change",
    [
        {"operator_callsign": "not a call"},
        {"operator_callsign": None},
        {"operator_callsign": "AB1CDEFGH"},  # no room left for the suffix
        {"link_suffix": "BC"},
        {"link_suffix": " "},
        {"tx": {"arm_minutes": 0}},
        {"tx": {"max_stream_s": 121}},
        {"tx": {"public_ok": ["reflector.example.test"]}},
        {"capture": {"retention_days": -1}},
        {"capture": {"max_gb": "lots"}},
        {"capture": {"retention_days": False}},
        {"capture": {"retention_days": "7"}},
        {"tx": {"max_stream_s": True}},
        {"tx": {"arm_minutes": "30"}},
        {"capture": {"only_sources": ["", "AB1CD"]}},
        {"capture": {"keep": True}},
        {"http": {"port": 1}},
        {"echo": {"max_s": 1}},
    ],
)
def test_a_bad_value_or_unknown_field_is_400_and_nothing_is_saved(tmp_path: Path, change: dict) -> None:
    async def body() -> None:
        async with serving(tmp_path) as (_bench, c):
            before = (tmp_path / "config.json").read_text(encoding="utf-8")
            settings = (await c.get("/api/settings")).json()
            r = await put(c, change)
            assert r.status_code == 400, r.text
            assert r.json()["error"]
            assert (tmp_path / "config.json").read_text(encoding="utf-8") == before
            assert (await c.get("/api/settings")).json() == settings

    run(body())


def test_capture_and_tx_changes_are_saved_and_a_lowered_limit_lowers_echo(tmp_path: Path) -> None:
    async def body() -> None:
        async with serving(tmp_path) as (_bench, c):
            change = {"capture": {"only_sources": [" ab1cd "], "retention_days": 7, "max_gb": 1.5}}
            r = await put(c, change)
            assert r.status_code == 200, r.text
            assert r.json()["capture"] == {"only_sources": ["ab1cd"], "retention_days": 7, "max_gb": 1.5}
            assert r.json()["notes"] == []
            r = await put(c, {"capture": {"retention_days": None}, "tx": {"arm_minutes": 10, "max_stream_s": 12}})
            assert r.status_code == 200, r.text
            got = r.json()
            assert got["capture"]["retention_days"] is None and got["capture"]["max_gb"] == 1.5
            assert got["tx"]["arm_minutes"] == 10 and got["tx"]["max_stream_s"] == 12
            assert len(got["notes"]) == 1 and "echo" in got["notes"][0]
            raw = saved(tmp_path)
            assert raw["capture"]["max_gb"] == 1.5 and raw["capture"]["retention_days"] is None
            assert raw["tx"]["max_stream_s"] == 12 and raw["echo"]["max_s"] == 12
            assert (await c.get("/api/status")).json()["echo"]["max_s"] == 12
            assert (await c.get("/api/status")).json()["tx"]["limits"]["max_stream_s"] == 12

    run(body())


def test_settings_cannot_change_while_armed(tmp_path: Path) -> None:
    async def body() -> None:
        async with serving(tmp_path) as (_bench, c):
            await armed(c)
            before = (tmp_path / "config.json").read_text(encoding="utf-8")
            r = await put(c, {"operator_callsign": "AB1CD"})
            assert r.status_code == 409 and "disarm first" in r.json()["error"]
            assert (tmp_path / "config.json").read_text(encoding="utf-8") == before
            assert (await c.get("/api/settings")).status_code == 200
            assert (await c.post("/api/tx/disarm")).status_code == 200
            assert (await put(c, {"tx": {"arm_minutes": 5}})).status_code == 200

    run(body())


def test_a_first_callsign_starts_the_links_that_could_not_link(fake_reflector, tmp_path: Path) -> None:
    async def body() -> None:
        fake = fake_reflector()
        host, port = await fake.start()
        config_path = write_config(tmp_path / "config.json", tmp_path / "data", host, port)
        raw = json.loads(config_path.read_text(encoding="utf-8"))
        config_path.write_text(json.dumps({**raw, "operator_callsign": None}), encoding="utf-8")
        daemon = Daemon(load_config(config_path), config_path=config_path, decoders=[])
        try:
            await daemon.start()
            [link] = daemon.links()
            assert link["running"] is False and "operator_callsign" in link["error"]
            assert daemon.settings()["operator_callsign"] is None
            # A suffix alone, with no callsign yet, is saved without linking.
            assert (await daemon.update_settings({"link_suffix": "D"}))["link_suffix"] == "D"
            assert not fake.clients
            await daemon.update_settings({"operator_callsign": "N0CALL"})
            await wait_until(lambda: fake.clients)
            assert [call for _kind, call, _module in fake.clients.values()] == ["N0CALL  D"]
            assert daemon.links()[0]["error"] is None
            with pytest.raises(DaemonError) as raised:
                await daemon.update_settings({"tx": {"arm_minutes": 241}})
            assert raised.value.status == 400
        finally:
            await daemon.stop()
            await fake.stop()

    run(body())
