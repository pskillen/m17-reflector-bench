"""The HTTP API, served for real by ``m17bench serve`` on 127.0.0.1 port 0, against the loopback fake reflector."""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import os
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from server._server_helpers import app_routes, datagrams, wait_until, write_config
from streams._streams_helpers import clean, make_stream

from m17bench.cli import build_parser
from m17bench.cli._common import CliError
from m17bench.cli.serve import run_serve
from m17bench.server.runtime import read_daemon_json, write_daemon_json
from m17bench.store import RecordingStore
from m17bench.store.paths import PathError


@pytest.fixture(autouse=True)
def no_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    monkeypatch.delenv("M17BENCH_C2FX_CLI", raising=False)


class Bench:
    def __init__(self, fake, data: Path, config: Path, base: str, token: str) -> None:
        self.fake, self.data, self.config, self.base, self.token = fake, data, config, base, token
        self.out = io.StringIO()  # what ``serve`` printed

    def client(self, **kw) -> httpx.AsyncClient:
        headers = {"Authorization": f"Bearer {self.token}", **kw.pop("headers", {})}
        return httpx.AsyncClient(base_url=self.base, headers=headers, timeout=5, **kw)


@contextlib.asynccontextmanager
async def serving(fake, tmp_path: Path, **link) -> AsyncIterator[Bench]:
    host, port = await fake.start()
    data = tmp_path / "data"
    config = write_config(tmp_path / "config.json", data, host, port, **link)
    args = build_parser().parse_args(["--config", str(config), "serve", "--data", str(data), "--port", "0"])
    stop = asyncio.Event()
    out = io.StringIO()
    task = asyncio.create_task(run_serve(args, stop=stop, out=out))
    try:
        await wait_until(lambda: read_daemon_json(data) is not None or task.done())
        state = read_daemon_json(data)
        assert state is not None, task.result()
        token = (data / "secret").read_text().strip()
        bench = Bench(fake, data, config, f"http://127.0.0.1:{state['port']}", token)
        bench.out = out
        yield bench
    finally:
        stop.set()
        await task
        await fake.stop()
    assert not (data / "daemon.json").exists()


async def _events(bench: Bench, got: list[dict], ready: asyncio.Event, types: str | None = None) -> None:
    async with bench.client() as c:
        params = {"types": types} if types else None
        async with c.stream("GET", "/api/events", params=params, timeout=None) as resp:
            assert resp.status_code == 200 and resp.headers["content-type"].startswith("text/event-stream")
            async for line in resp.aiter_lines():
                if line.startswith(": subscribed"):
                    ready.set()
                elif line.startswith("data: "):
                    got.append(json.loads(line[6:]))


def run(body) -> None:
    asyncio.run(body)


def test_auth_host_origin_and_pairing(fake_reflector, tmp_path: Path) -> None:
    async def body() -> None:
        async with serving(fake_reflector(), tmp_path) as bench, httpx.AsyncClient(base_url=bench.base) as anon:
            r = await anon.get("/api/status")
            assert r.status_code == 401 and "m17bench pair" in r.json()["error"]
            r = await anon.get("/api/status", headers={"Host": "evil.example"})
            assert r.status_code == 400
            r = await anon.get("/api/status", headers={"Host": "127.0.0.1:1"})  # not the listening port
            assert r.status_code == 400
            r = await anon.get("/api/status", headers={"Host": "127.0.0.1"})
            assert r.status_code == 401
            assert "pair a browser: run m17bench pair" in bench.out.getvalue()  # not a terminal: no token
            assert bench.token not in bench.out.getvalue()
            r = await anon.get("/api/status", headers={"Authorization": "Bearer " + "0" * 32})
            assert r.status_code == 401
            r = await anon.get("/", params={"t": bench.token})
            assert r.status_code == 200 and "m17bench" in anon.cookies
            assert "samesite=strict" in r.headers["set-cookie"].lower()
            r = await anon.get("/api/status")
            assert r.status_code == 200 and r.headers["x-frame-options"] == "DENY"
            r = await anon.put("/api/links/m17-tst/capture", json={"on": False})
            assert r.status_code == 403 and r.json() == {"error": "Origin must match Host"}
            r = await anon.put("/api/links/m17-tst/capture", json={"on": False}, headers={"Origin": bench.base})
            assert r.status_code == 200 and r.json()["capture"] is False

    run(body())


def test_status_then_a_stream_is_recorded_and_streamed(fake_reflector, tmp_path: Path) -> None:
    async def body() -> None:
        async with serving(fake_reflector(), tmp_path) as bench, bench.client() as c:
            await wait_until(lambda: bench.fake.clients)
            status = (await c.get("/api/status")).json()
            [link] = status["links"]
            assert link["id"] == "m17-tst" and link["state"] == "linked" and link["status"]["mode"] == "listen"
            assert 0 <= link["last_packet_age_s"] < 5
            assert status["operator_callsign"] == "N0CALL" and status["recordings"] == 0
            assert {d["name"] for d in status["decoders"]} == {"c2fx", "libcodec2"}

            got: list[dict] = []
            ready = asyncio.Event()
            reader = asyncio.create_task(_events(bench, got, ready, "stream_open,stream_close"))
            await asyncio.wait_for(ready.wait(), 5)
            await bench.fake.send_to_clients("T", datagrams(0xAC2B))
            await wait_until(lambda: any(e["type"] == "stream_close" for e in got))
            reader.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await reader
            assert [e["type"] for e in got] == ["stream_open", "stream_close"]
            close = got[1]
            assert close["recorded"] is True and close["whole"] is True and close["frames"] == 78

            listing = (await c.get("/api/recordings")).json()
            assert listing["total"] == 1 and listing["recordings"][0]["id"] == close["id"]
            rec_id = close["id"]
            report = (await c.get(f"/api/recordings/{rec_id}/report")).json()
            assert report["schema"] == 1 and report["verdict"]["whole"] is True
            both = (await c.get(f"/api/recordings/{rec_id}")).json()
            assert both["card"]["id"] == rec_id and both["report"]["id"] == rec_id

            r = await c.get(f"/api/recordings/{rec_id}/files/packets.ndjson")
            assert r.status_code == 200 and r.headers["content-type"].startswith("application/x-ndjson")
            assert len(r.text.splitlines()) == 79
            assert (await c.get(f"/api/recordings/{rec_id}/files/payload.c2")).status_code == 200
            assert (await c.get(f"/api/recordings/{rec_id}/files/audio.none.wav")).status_code == 404
            assert (await c.get(f"/api/recordings/{rec_id}/files/notes.txt")).status_code == 404
            for raw in (
                f"/api/recordings/{rec_id}/files/..%2Fsecret",
                f"/api/recordings/{rec_id}/files/../report.json",
            ):
                r = await c.get(httpx.URL(bench.base).copy_with(raw_path=raw.encode()))
                assert r.status_code in (400, 404) and bench.token not in r.text
            r = await c.get("/api/recordings/20990101T000000.000Z-T-0000")
            assert r.status_code == 404 and r.json() == {"error": "no such recording"}

            r = await c.patch(f"/api/recordings/{rec_id}", json={"label": "first", "tags": ["a"]})
            assert r.status_code == 200 and r.json()["label"] == "first"
            card = (await c.get(f"/api/recordings/{rec_id}")).json()["card"]
            assert card["label"] == "first" and card["tags"] == ["a"]
            assert (await c.patch(f"/api/recordings/{rec_id}", json={"colour": "red"})).status_code == 400

            assert (await c.delete(f"/api/recordings/{rec_id}")).status_code == 204
            assert (await c.get(f"/api/recordings/{rec_id}")).status_code == 404
            assert (await c.get("/api/recordings")).json()["total"] == 0

    run(body())


def test_recording_filters_counts_and_frames(fake_reflector, tmp_path: Path) -> None:
    async def body() -> None:
        async with serving(fake_reflector(), tmp_path) as bench, bench.client() as c:
            store = RecordingStore(bench.data)
            # FN 10 dropped, FN 20 arriving twice: one gap, one repeat.
            items = [item for item in clean(30) if item[0].frame_number != 10]
            twice = next(i for i, (p, _) in enumerate(items) if p.frame_number == 20)
            items.insert(twice + 1, (items[twice][0], items[twice][1] + 3))
            rough = store.write(make_stream(items), link="m17-tst", module="T")
            sent = store.write(
                make_stream([(p, t + 60_000) for p, t in clean(30)]), link="m17-other", module="T", sent_by="s1"
            )
            store.label(rough.id, label="Bench test")

            async def ids(**params) -> list[str]:
                r = await c.get("/api/recordings", params=params)
                assert r.status_code == 200
                return [card["id"] for card in r.json()["recordings"]]

            assert await ids() == [sent.id, rough.id]
            assert await ids(link="m17-tst") == [rough.id]
            assert await ids(ours="true") == [sent.id]
            assert await ids(ours="false") == [rough.id]
            assert await ids(label="bench TEST") == [rough.id]
            assert await ids(issues="true") == [rough.id]
            listing = (await c.get("/api/recordings")).json()["recordings"]
            counts = {card["id"]: card["counts"] for card in listing}
            assert counts[rough.id]["missing"] == 1 and counts[rough.id]["repeats"] == 1
            assert counts[sent.id]["missing"] == 0

            r = await c.get(f"/api/recordings/{rough.id}/frames")
            assert r.status_code == 200
            detail = r.json()
            frames = detail["frames"]
            assert len(frames) == len(items)
            gap = [f for f in frames if f["cls"] == "gap"]
            assert [(f["fn"], f["missing"]) for f in gap] == [(11, [10])]
            assert [f["fn"] for f in frames if f["cls"] == "repeat"] == [20]
            assert [f["cls"] for f in frames][-1] == "trailer"
            assert frames[0]["t_ms"] == 0.0 and frames[1]["t_ms"] == 40.0
            assert frames[0]["payload"] == items[0][0].payload.hex()
            [lsd] = detail["lsd"]
            assert lsd["index"] == 0 and lsd["src"] == "N0CALL" and lsd["dst"] == "BROADCAST"
            assert lsd["type"]["mode"] == "stream" and lsd["meta"]["kind"]

            assert (await c.get("/api/recordings/20990101T000000.000Z-T-0000/frames")).status_code == 404
            assert (await c.get("/api/recordings/nonsense/frames")).status_code == 404

    run(body())


def test_capture_off_announces_but_does_not_record(fake_reflector, tmp_path: Path) -> None:
    async def body() -> None:
        async with serving(fake_reflector(), tmp_path) as bench, bench.client() as c:
            await wait_until(lambda: bench.fake.clients)
            r = await c.put("/api/links/m17-tst/capture", json={"on": False})
            assert r.status_code == 200 and r.json()["capture"] is False
            assert json.loads(bench.config.read_text())["links"][0]["capture"] is False

            got: list[dict] = []
            ready = asyncio.Event()
            reader = asyncio.create_task(_events(bench, got, ready, "stream_close"))
            await asyncio.wait_for(ready.wait(), 5)
            await bench.fake.send_to_clients("T", datagrams(0x0B0B))
            await wait_until(lambda: got)
            reader.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await reader
            assert got[0]["recorded"] is False and "id" not in got[0]
            assert (await c.get("/api/recordings")).json()["total"] == 0

    run(body())


def test_link_routes_and_errors(fake_reflector, tmp_path: Path) -> None:
    async def body() -> None:
        async with serving(fake_reflector(), tmp_path, enabled=False) as bench, bench.client() as c:
            [link] = (await c.get("/api/links")).json()
            assert link["running"] is False and link["state"] == "stopped"
            r = await c.post("/api/links/m17-tst/up")
            assert r.status_code == 200
            await wait_until(lambda: bench.fake.clients)
            r = await c.post("/api/links/m17-tst/down")
            assert r.status_code == 200 and r.json()["running"] is False

            r = await c.post("/api/links", json={"host": "127.0.0.1", "port": 9, "module": "q", "enabled": False})
            assert r.status_code == 201 and r.json()["id"] == "127.0.0.1-q" and r.json()["module"] == "Q"
            assert (await c.post("/api/links", json={"id": "m17-tst", "host": "h", "module": "A"})).status_code == 409
            r = await c.post("/api/links", json={"host": "h", "module": "AB"})
            assert r.status_code == 400 and "module" in r.json()["error"]
            r = await c.put("/api/links/127.0.0.1-q", json={"module": "r"})
            assert r.status_code == 200 and r.json()["module"] == "R"
            assert (await c.put("/api/links/127.0.0.1-q", json={"host": "x"})).status_code == 400
            assert (await c.put("/api/links/nope", json={"capture": True})).status_code == 404
            saved = json.loads(bench.config.read_text())["links"]
            assert [x["id"] for x in saved] == ["m17-tst", "127.0.0.1-q"] and saved[1]["module"] == "R"
            assert (await c.delete("/api/links/127.0.0.1-q")).status_code == 204
            assert [x["id"] for x in json.loads(bench.config.read_text())["links"]] == ["m17-tst"]

            assert (await c.get("/api/recordings", params={"limit": 501})).status_code == 400
            assert (await c.get("/api/events", params={"types": "nonsense"})).status_code == 400
            r = await c.get("/api/nowhere")
            assert r.status_code == 404 and r.json() == {"error": "not found"}

            spec = (await c.get("/api/openapi.json")).json()
            paths = {(m.upper(), p) for p, ops in spec["paths"].items() for m in ops}
            web = {("GET", "/"), ("GET", "/assets/{path:path}"), ("WS", "/api/ws"), ("GET", "/api/openapi.json")}
            assert app_routes(tmp_path) == paths | web  # the routes outside the OpenAPI document
            expected = {
                ("GET", "/api/status"),
                ("GET", "/api/links"),
                ("POST", "/api/links"),
                ("PUT", "/api/links/{link_id}"),
                ("DELETE", "/api/links/{link_id}"),
                ("POST", "/api/links/{link_id}/up"),
                ("POST", "/api/links/{link_id}/down"),
                ("PUT", "/api/links/{link_id}/capture"),
                ("GET", "/api/recordings"),
                ("GET", "/api/recordings/{rec_id}"),
                ("GET", "/api/recordings/{rec_id}/report"),
                ("GET", "/api/recordings/{rec_id}/frames"),
                ("GET", "/api/recordings/{rec_id}/files/{name}"),
                ("PATCH", "/api/recordings/{rec_id}"),
                ("DELETE", "/api/recordings/{rec_id}"),
                ("POST", "/api/recordings/prune"),
                ("GET", "/api/clips"),
                ("POST", "/api/clips"),
                ("POST", "/api/clips/from-recording"),
                ("GET", "/api/clips/{clip}/preview.wav"),
                ("POST", "/api/compare"),
                ("POST", "/api/token/rotate"),
                ("GET", "/api/pair"),
                ("GET", "/api/pair.svg"),
                ("GET", "/api/tls"),
                ("GET", "/api/tls/ca.pem"),
                ("GET", "/api/tls/ca.crt"),
                ("GET", "/api/events"),
                ("POST", "/api/tx/arm"),
                ("POST", "/api/tx/disarm"),
                ("POST", "/api/tx/stop"),
                ("POST", "/api/sends"),
                ("PUT", "/api/echo"),
                ("GET", "/api/settings"),
                ("PUT", "/api/settings"),
            }
            assert paths == expected
            assert (await c.get("/docs")).status_code == 404

    run(body())


def test_turning_the_lstn_fallback_off_relinks_and_is_saved(fake_reflector, tmp_path: Path) -> None:
    async def body() -> None:
        async with serving(fake_reflector(accept_lstn=False), tmp_path) as bench, bench.client() as c:
            await wait_until(lambda: bench.fake.count(b"CONN") >= 1)
            [link] = (await c.get("/api/links")).json()
            assert link["lstn_fallback"] is True
            r = await c.put("/api/links/m17-tst", json={"lstn_fallback": False})
            assert r.status_code == 200 and r.json()["lstn_fallback"] is False
            conns = bench.fake.count(b"CONN")

            async def refused() -> bool:
                return (await c.get("/api/links")).json()[0]["state"] == "refused"

            for _ in range(100):
                if await refused():
                    break
                await asyncio.sleep(0.05)
            assert await refused() and bench.fake.count(b"CONN") == conns
            assert json.loads(bench.config.read_text())["links"][0]["lstn_fallback"] is False

    run(body())


def test_a_second_serve_refuses_while_daemon_json_names_a_live_pid(tmp_path: Path) -> None:
    data = tmp_path / "data"
    data.mkdir()
    write_daemon_json(data, "127.0.0.1", 8770)  # this test's own pid: alive
    args = build_parser().parse_args(["--config", str(tmp_path / "none.json"), "serve", "--data", str(data)])
    with pytest.raises(CliError, match="already running"):
        asyncio.run(run_serve(args))
    assert read_daemon_json(data)["pid"] == os.getpid()


@pytest.mark.parametrize(
    ("argv", "words"),
    [
        (["--lan", "0.0.0.0"], "every interface"),
        (["--lan", "::"], "every interface"),
        (["--lan", "*"], "every interface"),
        (["--lan", "8.8.8.8"], "private LAN or loopback"),
        (["--lan", "fe80::1%eth0"], "unscoped"),
        (["--lan", "169.254.1.1", "--tls"], "private LAN or loopback"),
        (["--lan", "fe80::1"], "private LAN or loopback"),
        (["--lan", "198.18.0.1"], "private LAN or loopback"),
        (["--lan", "192.0.2.1"], "private LAN or loopback"),
        (["--lan", "fc00::1"], "private LAN or loopback"),
        (["--lan", "192.168.1.20", "--no-tls"], "--allow-plain-http"),
    ],
)
def test_serve_refuses_a_bad_listen_address(tmp_path: Path, argv: list[str], words: str) -> None:
    data = tmp_path / "data"
    args = build_parser().parse_args(["--config", str(tmp_path / "none.json"), "serve", "--data", str(data), *argv])
    with pytest.raises(CliError, match=words):
        asyncio.run(run_serve(args))
    assert not (data / "daemon.json").exists()


def test_plain_http_on_a_lan_address_needs_the_named_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def no_listen(host: str, port: int):
        raise CliError("stopped before listening")

    monkeypatch.setattr("m17bench.cli.serve._listen", no_listen)
    data = tmp_path / "data"
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"http": {"bind": "192.168.1.20", "tls": "off"}}))
    base = ["--config", str(config), "serve", "--data", str(data)]
    with pytest.raises(CliError, match="sends the token unencrypted; add --allow-plain-http"):
        asyncio.run(run_serve(build_parser().parse_args(base)))
    assert "warning" not in capsys.readouterr().err
    with pytest.raises(CliError, match="stopped before listening"):
        asyncio.run(run_serve(build_parser().parse_args([*base, "--allow-plain-http"])))
    assert capsys.readouterr().err.count("warning: plain HTTP on a LAN address") == 1
    config.write_text(json.dumps({"http": {"bind": "192.168.1.20", "tls": "off", "allow_plain_http": True}}))
    with pytest.raises(CliError, match="stopped before listening"):
        asyncio.run(run_serve(build_parser().parse_args(base)))
    assert "warning: plain HTTP" in capsys.readouterr().err


def test_file_route_refusals_reach_the_handler(fake_reflector, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import m17bench.server.app as app_module

    entered: list[str] = []
    refused: list[str] = []
    real_folder, real_inside = app_module._folder, app_module.inside

    def folder(daemon, rec_id):
        entered.append(rec_id)
        return real_folder(daemon, rec_id)

    def inside(root, path):
        try:
            return real_inside(root, path)
        except PathError:
            refused.append(str(path))
            raise

    monkeypatch.setattr(app_module, "_folder", folder)
    monkeypatch.setattr(app_module, "inside", inside)

    async def body() -> None:
        async with serving(fake_reflector(), tmp_path) as bench, bench.client() as c:
            await wait_until(lambda: bench.fake.clients)
            await bench.fake.send_to_clients("T", datagrams(0xAC2B))
            await wait_until(lambda: len(RecordingStore(bench.data).list()) == 1)
            rec_id = RecordingStore(bench.data).list()[0]["id"]
            folder_path = RecordingStore(bench.data).path_of(rec_id)
            secret = bench.data / "secret"
            (folder_path / "x.json").symlink_to(os.path.relpath(secret, folder_path))
            assert (folder_path / "x.json").read_text() == secret.read_text()  # the link would leak the token
            (folder_path / ".hidden.json").write_text('{"hidden": "planted"}')
            (folder_path / "a b.json").write_text('{"spaced": "planted"}')

            for name, planted in (
                ("x.json", None),
                (".hidden.json", "hidden"),
                ("a%20b.json", "spaced"),
                ("a%00.json", None),
            ):
                entered.clear()
                raw = f"/api/recordings/{rec_id}/files/{name}"
                r = await c.get(httpx.URL(bench.base).copy_with(raw_path=raw.encode()))
                assert r.status_code == 404 and r.json() == {"error": "not found"}, name
                assert entered == [rec_id], name  # routing matched: get_file refused it
                assert bench.token not in r.text and (planted is None or planted not in r.text)
            assert refused == ["x.json"]  # the symlink passed the name check and inside() refused it

    run(body())
