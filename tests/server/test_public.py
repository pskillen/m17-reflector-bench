"""``http.public_url``: the bench behind a reverse proxy that strips the base path and sends the public Host. Requests
are made to 127.0.0.1 with the headers such a proxy would send; ``m17.example.test`` is never resolved. The only
reflector is the loopback fake, and it never receives a stream unless a test says the public URL may transmit."""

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
from starlette.responses import PlainTextResponse
from starlette.testclient import TestClient
from starlette.websockets import WebSocket, WebSocketDisconnect

from m17bench.cli import build_parser, main
from m17bench.cli._common import CliError
from m17bench.cli.serve import run_serve
from m17bench.config import ConfigError, load_config, normalise_public_url
from m17bench.secret import cookie_for
from m17bench.server.auth import AuthMiddleware
from m17bench.server.runtime import read_daemon_json

HOST = "m17.example.test"
BASE = f"https://{HOST}/m17"
ORIGIN = f"https://{HOST}"
PROXIED = {"Host": HOST, "X-Forwarded-Proto": "https"}
CLIP = "builtin:test_transmission"


@pytest.fixture(autouse=True)
def no_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    monkeypatch.delenv("M17BENCH_C2FX_CLI", raising=False)


class Bench:
    def __init__(self, fake, data: Path, config: Path, base: str, token: str, out: io.StringIO) -> None:
        self.fake, self.data, self.config, self.base, self.token, self.out = fake, data, config, base, token, out

    def local(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(base_url=self.base, headers={"Authorization": f"Bearer {self.token}"}, timeout=5)

    def public(self, **headers: str) -> httpx.AsyncClient:
        """As the proxy would call, with the token as a Bearer header."""
        headers = {**PROXIED, "Authorization": f"Bearer {self.token}", **headers}
        return httpx.AsyncClient(base_url=self.base, headers=headers, timeout=5)

    def anon(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(base_url=self.base, timeout=5)

    def streams(self) -> list[bytes]:
        return [d for d, _ in self.fake.received if d[:4] in (b"M17 ", b"M17P")]


@contextlib.asynccontextmanager
async def serving(fake, tmp_path: Path, http: dict | None = None, **link) -> AsyncIterator[Bench]:
    host, port = await fake.start()
    data = tmp_path / "data"
    config = write_config(tmp_path / "config.json", data, host, port, **link)
    raw = json.loads(config.read_text())
    raw["http"] = {"public_url": f"{BASE}/"} if http is None else http
    config.write_text(json.dumps(raw))
    args = build_parser().parse_args(["--config", str(config), "serve", "--data", str(data), "--port", "0"])
    stop = asyncio.Event()
    out = io.StringIO()
    task = asyncio.create_task(run_serve(args, stop=stop, out=out))
    try:
        await wait_until(lambda: read_daemon_json(data) is not None or task.done())
        state = read_daemon_json(data)
        assert state is not None, task.result()
        token = (data / "secret").read_text().strip()
        yield Bench(fake, data, config, f"http://127.0.0.1:{state['port']}", token, out)
    finally:
        stop.set()
        await task
        await fake.stop()


async def armed(c: httpx.AsyncClient) -> bool:
    return (await c.get("/api/status")).json()["tx"]["armed"]


def refused(r: httpx.Response) -> bool:
    return r.status_code == 403 and r.json()["refusal"] == "public_host"


def test_public_host_is_accepted_and_every_other_host_still_refused(fake_reflector, tmp_path: Path) -> None:
    async def body() -> None:
        async with serving(fake_reflector(), tmp_path) as bench, bench.anon() as anon:
            for host in (HOST, f"{HOST}:443", HOST.upper()):
                r = await anon.get("/api/status", headers={"Host": host})
                assert r.status_code == 401, host  # the token is still required
            for host in (
                "evil.example.test",
                f"{HOST}.evil.test",
                f"a.{HOST}",
                f"{HOST}:8443",
                f"{HOST}:80",
                f"{HOST}.",
            ):
                r = await anon.get("/api/status", headers={"Host": host})
                assert r.status_code == 400, host
            assert (await anon.get("/api/status")).status_code == 401  # loopback is as before
            assert "public URL https://m17.example.test/m17/" in bench.out.getvalue()
            assert "arming and sending from there: refused" in bench.out.getvalue()

    asyncio.run(body())


def test_pairing_cookie_redirect_and_origin_on_the_public_url(fake_reflector, tmp_path: Path) -> None:
    async def body() -> None:
        async with serving(fake_reflector(), tmp_path) as bench, bench.anon() as anon:
            r = await anon.get("/api/status", params={"t": bench.token, "limit": "1"}, headers=PROXIED)
            assert r.status_code == 200
            assert f'content="0;url={BASE}/api/status?limit=1"' in r.text
            cookie = r.headers["set-cookie"].lower()
            attributes = {part.strip() for part in cookie.split(";")}
            assert {"path=/m17", "secure", "httponly", "samesite=strict"} <= attributes

            # On the listen address the cookie is as it was: the whole host, and not Secure over plain HTTP.
            local = await anon.get("/", params={"t": bench.token})
            attributes = {part.strip() for part in local.headers["set-cookie"].lower().split(";")}
            assert "path=/" in attributes and "secure" not in attributes

            anon.cookies.clear()
            headers = {**PROXIED, "Cookie": f"mb={cookie_for(bench.token)}"}
            assert (await anon.get("/api/status", headers=headers)).status_code == 200
            for origin in (None, f"http://{HOST}", "https://evil.example.test", bench.base):
                extra = {} if origin is None else {"Origin": origin}
                r = await anon.put("/api/links/m17-tst/capture", json={"on": False}, headers={**headers, **extra})
                assert r.status_code == 403 and r.json() == {"error": "Origin must match Host"}, origin
            r = await anon.put("/api/links/m17-tst/capture", json={"on": False}, headers={**headers, "Origin": ORIGIN})
            assert r.status_code == 200 and r.json()["capture"] is False
            # The public origin is no good on the listen address.
            r = await anon.put(
                "/api/links/m17-tst/capture",
                json={"on": True},
                headers={"Cookie": f"mb={cookie_for(bench.token)}", "Origin": ORIGIN},
            )
            assert r.status_code == 403

            # A redirect the framework makes itself (a trailing slash) stays under the base path.
            r = await anon.get("/api/status/", headers=headers)
            assert r.status_code == 307 and r.headers["location"] == f"{BASE}/api/status"

    asyncio.run(body())


def test_pairing_links_use_the_public_url(fake_reflector, tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    async def body() -> None:
        async with serving(fake_reflector(), tmp_path) as bench:
            wanted = f"{BASE}/?t={bench.token}"
            async with bench.public() as public, bench.local() as local:
                assert (await public.get("/api/pair")).json() == {"url": wanted}
                assert (await local.get("/api/pair")).json() == {"url": wanted}
                assert (await public.get("/api/pair.svg")).status_code == 200
            argv = ["--config", str(bench.config), "pair", "--json", "--data", str(bench.data)]
            assert await asyncio.to_thread(main, argv) == 0
            assert json.loads(capsys.readouterr().out)["url"] == wanted
            assert await asyncio.to_thread(main, [*argv, "--local"]) == 0
            assert json.loads(capsys.readouterr().out)["url"] == f"{bench.base}/?t={bench.token}"

    asyncio.run(body())


# Every write the API has: (method, path, body). Those in REFUSED_PUBLICLY arm or can lead to a send.
REFUSED_PUBLICLY = [
    ("POST", "/api/tx/arm", None),
    ("POST", "/api/tx/arm", {"minutes": 1, "public_ok": ["reflector.example.test"]}),
    ("POST", "/api/sends", {"clip": CLIP}),
    ("PUT", "/api/echo", {"enabled": True}),
    ("PUT", "/api/echo", {"sources": ["AB1CD"]}),
    ("PUT", "/api/echo", {"enabled": False, "delay_s": 1}),
    ("PUT", "/api/echo", {}),
]
ALLOWED_PUBLICLY = {
    ("POST", "/api/tx/disarm"),
    ("POST", "/api/tx/stop"),
    ("PUT", "/api/echo"),
    ("POST", "/api/links"),
    ("PUT", "/api/links/{link_id}"),
    ("DELETE", "/api/links/{link_id}"),
    ("POST", "/api/links/{link_id}/up"),
    ("POST", "/api/links/{link_id}/down"),
    ("PUT", "/api/links/{link_id}/capture"),
    ("POST", "/api/recordings/prune"),
    ("PATCH", "/api/recordings/{rec_id}"),
    ("DELETE", "/api/recordings/{rec_id}"),
    ("POST", "/api/token/rotate"),
}


def test_public_requests_cannot_arm_or_send(fake_reflector, tmp_path: Path) -> None:
    async def body() -> None:
        async with serving(fake_reflector(), tmp_path) as bench:
            await wait_until(lambda: bench.fake.clients)
            cookie = {**PROXIED, "Cookie": f"mb={cookie_for(bench.token)}", "Origin": ORIGIN}
            # A proxy that forgot to set Host sends the listener's own: its other headers still restrict the request.
            forgot = {"X-Forwarded-Proto": "https", "Authorization": f"Bearer {bench.token}"}
            cloudflare = {"Cf-Connecting-Ip": "192.0.2.1", "Authorization": f"Bearer {bench.token}"}
            async with bench.local() as local, bench.anon() as anon:
                for headers in (
                    {**PROXIED, "Authorization": f"Bearer {bench.token}"},
                    cookie,
                    {"Host": HOST, "Authorization": f"Bearer {bench.token}"},
                    forgot,
                    cloudflare,
                ):
                    for method, path, data in REFUSED_PUBLICLY:
                        r = await anon.request(method, path, json=data, headers=headers)
                        assert refused(r), (method, path, data, headers, r.text)
                    status = (await local.get("/api/status")).json()
                    assert status["tx"]["armed"] is False and status["echo"]["enabled"] is False
                    assert status["tx"]["public_ok"] == [] and status["echo"]["sources"] == []
                # Without the token it is still 401, not a hint about what is refused.
                assert (await anon.post("/api/tx/arm", headers=PROXIED)).status_code == 401

                # Armed from the computer itself: the public URL still cannot send, or move or start a link.
                assert (await local.post("/api/tx/arm")).status_code == 200
                async with bench.public() as public:
                    for method, path, data in REFUSED_PUBLICLY:
                        assert refused(await public.request(method, path, json=data)), (method, path, data)
                    new = {"host": "127.0.0.1", "port": 9, "module": "A"}
                    assert refused(await public.post("/api/links", json=new))
                    assert refused(await public.put("/api/links/m17-tst", json={"module": "A"}))
                    assert refused(await public.post("/api/links/m17-tst/up"))
                    assert (await public.put("/api/links/m17-tst/capture", json={"on": False})).status_code == 200
                    assert (await public.post("/api/links/m17-tst/down")).status_code == 200
                    assert refused(await public.put("/api/links/m17-tst/capture", json={"on": True}))
                    [link] = (await local.get("/api/links")).json()
                    assert link["module"] == "T" and link["running"] is False
                    # Stopping is always allowed.
                    assert (await public.put("/api/echo", json={"enabled": False})).status_code == 200
                    assert (await public.post("/api/tx/stop")).status_code == 200
                    r = await public.post("/api/tx/disarm")
                    assert r.status_code == 200 and r.json()["armed"] is False
                    # Disarmed again, links are managed as usual.
                    assert (await public.post("/api/links/m17-tst/up")).status_code == 200
                    assert (await public.get("/api/recordings")).status_code == 200
                    assert (await public.get("/api/status")).status_code == 200
            assert bench.streams() == []

    asyncio.run(body())


def test_every_write_route_is_refused_publicly_unless_listed(fake_reflector, tmp_path: Path) -> None:
    """A new write route is refused through the public URL until someone adds it to the list on purpose."""

    async def body() -> None:
        async with serving(fake_reflector(), tmp_path) as bench, bench.public() as public, bench.local() as local:
            spec = (await local.get("/api/openapi.json")).json()
            writes = {
                (method.upper(), path)
                for path, methods in spec["paths"].items()
                for method in methods
                if method in ("post", "put", "patch", "delete")
            }
            assert ALLOWED_PUBLICLY <= writes
            for method, path in sorted(writes - ALLOWED_PUBLICLY):
                assert refused(await public.request(method, path)), (method, path)
            for method in ("POST", "DELETE"):
                assert refused(await public.request(method, "/api/not-a-route"))
            assert refused(await public.post("/api/tx/arm/"))
            assert writes - ALLOWED_PUBLICLY == {("POST", "/api/tx/arm"), ("POST", "/api/sends")}

    asyncio.run(body())


def test_public_allow_transmit_lifts_the_refusal(fake_reflector, tmp_path: Path) -> None:
    async def body() -> None:
        http = {"public_url": BASE, "public_allow_transmit": True}
        async with serving(fake_reflector(), tmp_path, http=http) as bench, bench.public() as public:
            await wait_until(lambda: bench.fake.clients)
            r = await public.put("/api/echo", json={"delay_s": 1})
            assert r.status_code == 200
            r = await public.post("/api/tx/arm")
            assert r.status_code == 200 and await armed(public)
            assert (await public.post("/api/tx/disarm")).status_code == 200
            assert "arming and sending from there: ALLOWED" in bench.out.getvalue()

    asyncio.run(body())


def test_without_a_public_url_nothing_changes(fake_reflector, tmp_path: Path) -> None:
    async def body() -> None:
        async with serving(fake_reflector(), tmp_path, http={}) as bench:
            async with bench.public() as public:
                assert (await public.get("/api/status")).status_code == 400
            async with bench.local() as local:
                r = await local.post("/api/tx/arm", headers={"X-Forwarded-Proto": "https"})
                assert r.status_code == 200
                assert (await local.get("/api/pair")).json()["url"].startswith("http://127.0.0.1:")
                await local.post("/api/tx/disarm")

    asyncio.run(body())


def test_websocket_host_and_origin_on_the_public_url(tmp_path: Path) -> None:
    class Tokens:
        def current(self) -> str:
            return "0" * 32

    async def echo(scope, receive, send) -> None:
        if scope["type"] != "websocket":
            return await PlainTextResponse("ok")(scope, receive, send)
        ws = WebSocket(scope, receive, send)
        await ws.accept()
        await ws.send_text("ok")
        await ws.close()

    app = AuthMiddleware(echo, bind="127.0.0.1", tokens=Tokens(), public_url=f"{BASE}/")
    client = TestClient(app)
    paired = {"host": HOST, "cookie": f"mb={cookie_for('0' * 32)}"}
    with client.websocket_connect("/ws", headers={**paired, "origin": ORIGIN}) as ws:
        assert ws.receive_text() == "ok"
    for headers in (
        {**paired, "origin": "https://evil.example.test"},
        {**paired, "origin": f"http://{HOST}"},
        {**paired, "host": "evil.example.test", "origin": "https://evil.example.test"},
        {"host": HOST, "origin": ORIGIN},
    ):
        with pytest.raises(WebSocketDisconnect), client.websocket_connect("/ws", headers=headers) as ws:
            ws.receive_text()


@pytest.mark.parametrize(
    ("given", "normalised"),
    [
        (None, None),
        ("https://m17.example.test/m17/", "https://m17.example.test/m17/"),
        ("https://M17.Example.test:443/m17", "https://m17.example.test/m17/"),
        ("https://m17.example.test", "https://m17.example.test/"),
        ("https://m17.example.test:8443/a/b", "https://m17.example.test:8443/a/b/"),
    ],
)
def test_public_url_is_normalised(given, normalised) -> None:
    assert normalise_public_url(given) == normalised


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "m17.example.test/m17/",
        "http://m17.example.test/m17/",
        "https://localhost/m17/",
        "https://bench.localhost/",
        "https://127.0.0.1/",
        "https://192.168.1.20/",
        "https://[::1]/",
        "https://*.example.test/",
        "https://user@m17.example.test/",
        "https://m17.example.test/?a=1",
        "https://m17.example.test/#x",
        "https://m17.example.test/../",
        "https://m17.example.test//m17/",
        "https://m17.example.test/m17;x/",
        "https://m17.example.test:0/",
        "https://m17.example.test:99999/",
        5,
    ],
)
def test_bad_public_urls_are_refused(bad) -> None:
    with pytest.raises(ConfigError):
        normalise_public_url(bad)


def test_bad_public_config_is_refused_and_public_addresses_still_are(tmp_path: Path) -> None:
    config = tmp_path / "config.json"
    for http in ({"public_url": "http://m17.example.test/"}, {"public_allow_transmit": "false"}):
        config.write_text(json.dumps({"http": http}))
        with pytest.raises(ConfigError, match="http.public_"):
            load_config(config)
    config.write_text(json.dumps({"http": {"bind": "8.8.8.8", "public_url": f"{BASE}/"}}))
    argv = ["--config", str(config), "serve", "--data", str(tmp_path / "data")]
    with pytest.raises(CliError, match="private LAN or loopback"):
        asyncio.run(run_serve(build_parser().parse_args(argv)))
