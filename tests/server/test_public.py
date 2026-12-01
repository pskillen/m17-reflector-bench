"""``http.public_url``: the web view behind a reverse proxy that strips the base path and sends the public Host. Requests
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
from server._server_helpers import app_routes, wait_until, write_config
from starlette.responses import PlainTextResponse, RedirectResponse
from starlette.testclient import TestClient
from starlette.websockets import WebSocket, WebSocketDisconnect
from websockets.asyncio.client import connect
from websockets.exceptions import InvalidStatus

from m17bench.cli import build_parser, main
from m17bench.cli._common import CliError
from m17bench.cli.serve import run_serve
from m17bench.config import ConfigError, load_config, normalise_public_url
from m17bench.secret import cookie_for
from m17bench.server.auth import COOKIE, AuthMiddleware
from m17bench.server.runtime import read_daemon_json
from m17bench.tx import TxLimits

HOST = "m17.example.test"
BASE = f"https://{HOST}/m17"
ORIGIN = f"https://{HOST}"
PROXIED = {"Host": HOST, "X-Forwarded-Proto": "https", "X-Forwarded-For": "192.0.2.1"}
CLIP = "builtin:test_transmission"
FAST = TxLimits(spacing_s=0.3, busy_quiet_s=0.2, busy_wait_s=0.6)

# Every route the API has, classified for the public URL. A route missing here fails
# test_every_route_is_classified_for_the_public_url until someone decides what it is.
ROUTES = {
    ("GET", "/"): "static",
    ("GET", "/assets/{path:path}"): "static",
    ("WS", "/api/ws"): "web",
    ("GET", "/api/status"): "web",
    ("GET", "/api/links"): "web",
    ("POST", "/api/links"): "web",
    ("PUT", "/api/links/{link_id}"): "web",
    ("DELETE", "/api/links/{link_id}"): "web",
    ("POST", "/api/links/{link_id}/up"): "web",
    ("POST", "/api/links/{link_id}/down"): "web",
    ("PUT", "/api/links/{link_id}/capture"): "web",
    ("GET", "/api/recordings"): "web",
    ("GET", "/api/recordings/{rec_id}"): "web",
    ("GET", "/api/recordings/{rec_id}/report"): "web",
    ("GET", "/api/recordings/{rec_id}/frames"): "web",
    ("GET", "/api/recordings/{rec_id}/files/{name}"): "web",
    ("PATCH", "/api/recordings/{rec_id}"): "web",
    ("DELETE", "/api/recordings/{rec_id}"): "web",
    ("POST", "/api/recordings/prune"): "web",
    ("GET", "/api/clips"): "web",
    ("POST", "/api/clips"): "web",
    ("POST", "/api/clips/from-recording"): "web",
    ("GET", "/api/clips/{clip}/preview.wav"): "web",
    ("POST", "/api/compare"): "web",
    ("POST", "/api/token/rotate"): "web",
    ("GET", "/api/pair"): "web",
    ("GET", "/api/pair.svg"): "web",
    ("GET", "/api/tls"): "web",
    ("GET", "/api/tls/ca.pem"): "web",
    ("GET", "/api/tls/ca.crt"): "web",
    ("GET", "/api/events"): "web",
    ("POST", "/api/tx/disarm"): "web",
    ("POST", "/api/tx/stop"): "web",
    ("PUT", "/api/echo"): "web",
    ("GET", "/api/settings"): "web",
    ("PUT", "/api/settings"): "web",
    ("POST", "/api/tx/arm"): "transmit",
    ("POST", "/api/sends"): "transmit",
    ("GET", "/api/openapi.json"): "refused",
}
MADE_UP = {
    "{link_id}": "zz-none",
    "{rec_id}": "20260101T000000Z-none",
    "{name}": "report.json",
    "{clip}": "builtin:tone",
    "{path:path}": "app.js",
}


@pytest.fixture(autouse=True)
def no_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    monkeypatch.delenv("M17BENCH_C2FX_CLI", raising=False)


class Bench:
    def __init__(self, fake, data: Path, config: Path, base: str, token: str, out: io.StringIO) -> None:
        self.fake, self.data, self.config, self.base, self.token = fake, data, config, base, token
        self.out = out

    def local(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(base_url=self.base, headers={"Authorization": f"Bearer {self.token}"}, timeout=5)

    def paired(self) -> dict[str, str]:
        """The headers of a paired browser on the public URL, as the proxy passes them on."""
        return {**PROXIED, "Cookie": f"{COOKIE}={cookie_for(self.token)}", "Origin": ORIGIN}

    def public(self, **headers: str) -> httpx.AsyncClient:
        return httpx.AsyncClient(base_url=self.base, headers={**self.paired(), **headers}, timeout=5)

    def anon(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(base_url=self.base, timeout=5)

    def streams(self) -> list[bytes]:
        return [d for d, _ in self.fake.received if d[:4] in (b"M17 ", b"M17P")]


@contextlib.asynccontextmanager
async def serving(fake, tmp_path: Path, http: dict | None = None, **link) -> AsyncIterator[Bench]:
    host, port = await fake.start()
    tmp_path.mkdir(parents=True, exist_ok=True)
    data = tmp_path / "data"
    config = write_config(tmp_path / "config.json", data, host, port, **link)
    raw = json.loads(config.read_text())
    raw["http"] = {"public_url": f"{BASE}/"} if http is None else http
    config.write_text(json.dumps(raw))
    args = build_parser().parse_args(["--config", str(config), "serve", "--data", str(data), "--port", "0"])
    stop = asyncio.Event()
    out = io.StringIO()
    task = asyncio.create_task(run_serve(args, stop=stop, out=out, tx_limits=FAST))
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


def refused(r: httpx.Response, code: str) -> bool:
    return r.status_code == 403 and r.json()["refusal"] == code


async def first_line(c: httpx.AsyncClient, path: str, **kw) -> tuple[int, str | None]:
    """The status of a streamed GET and its first line, closing it there."""
    async with c.stream("GET", path, **kw) as resp:
        if resp.status_code != 200:
            await resp.aread()
            return resp.status_code, None
        async for line in resp.aiter_lines():
            return 200, line
    return 200, None


async def talking(c: httpx.AsyncClient) -> None:
    """Until the link is linked in talk mode with its designation, as a send needs."""
    for _ in range(250):
        [link] = (await c.get("/api/links")).json()
        status = link["status"] or {}
        if link["state"] == "linked" and status.get("mode") == "talk" and status.get("designation"):
            return
        await asyncio.sleep(0.02)
    raise AssertionError("the link did not reach talk mode")


def test_public_host_is_accepted_and_every_other_host_still_refused(fake_reflector, tmp_path: Path) -> None:
    async def body() -> None:
        async with serving(fake_reflector(), tmp_path) as bench, bench.anon() as anon:
            for host in (HOST, f"{HOST}:443", HOST.upper()):
                r = await anon.get("/api/status", headers={"Host": host})
                assert r.status_code == 401, host  # the cookie is still required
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


def test_pairing_only_at_the_base_with_a_secure_cookie_under_its_path(fake_reflector, tmp_path: Path) -> None:
    async def body() -> None:
        async with serving(fake_reflector(), tmp_path) as bench, bench.anon() as anon:
            r = await anon.get("/api/status", params={"t": bench.token}, headers=PROXIED)
            assert refused(r, "public_route") and "set-cookie" not in r.headers
            assert (await anon.get("/", params={"t": "0" * 32}, headers=PROXIED)).status_code == 401

            r = await anon.get("/", params={"t": bench.token}, headers=PROXIED)
            assert r.status_code == 200
            assert f'content="0;url={BASE}/"' in r.text
            name, _, rest = r.headers["set-cookie"].partition("=")
            assert name == "m17bench"
            attributes = {part.strip() for part in rest.lower().split(";")}
            assert {"path=/m17/", "secure", "httponly", "samesite=strict"} <= attributes

            # On the listen address the cookie is as it was: the whole host, and not Secure over plain HTTP.
            anon.cookies.clear()
            local = await anon.get("/api/status", params={"t": bench.token})
            assert local.status_code == 200 and local.headers["set-cookie"].startswith("m17bench=")
            attributes = {part.strip() for part in local.headers["set-cookie"].lower().split(";")}
            assert "path=/" in attributes and "secure" not in attributes
            anon.cookies.clear()

            headers = {k: v for k, v in bench.paired().items() if k != "Origin"}
            assert (await anon.get("/api/status", headers=headers)).status_code == 200
            for origin in (None, f"http://{HOST}", "https://evil.example.test", bench.base):
                extra = {} if origin is None else {"Origin": origin}
                r = await anon.put("/api/links/m17-tst/capture", json={"on": False}, headers={**headers, **extra})
                assert r.status_code == 403 and r.json() == {"error": "Origin must match Host"}, origin
            r = await anon.put("/api/links/m17-tst/capture", json={"on": False}, headers=bench.paired())
            assert r.status_code == 200 and r.json()["capture"] is False
            # The public origin is no good on the listen address.
            r = await anon.put(
                "/api/links/m17-tst/capture",
                json={"on": True},
                headers={"Cookie": f"m17bench={cookie_for(bench.token)}", "Origin": ORIGIN},
            )
            assert r.status_code == 403

    asyncio.run(body())


def test_the_agent_token_is_refused_through_the_public_url(fake_reflector, tmp_path: Path) -> None:
    async def body() -> None:
        async with serving(fake_reflector(), tmp_path) as bench, bench.anon() as anon:
            bearer = {"Authorization": f"Bearer {bench.token}"}
            for headers in (
                {"Host": HOST, **bearer},
                {**PROXIED, **bearer},
                {"X-Forwarded-For": "192.0.2.1", **bearer},  # a proxy that forgot to set Host
                {"Cf-Connecting-Ip": "192.0.2.1", **bearer},
                {**bench.paired(), **bearer},  # a good cookie does not excuse it
                {**bench.paired(), "Authorization": "Basic eDp5"},
            ):
                r = await anon.get("/api/status", headers=headers)
                assert refused(r, "public_bearer"), headers
                assert "loopback and the LAN only" in r.json()["error"]
            # Loopback, no proxy header: the token works as before.
            assert (await anon.get("/api/status", headers=bearer)).status_code == 200

    asyncio.run(body())


def test_public_events_need_the_public_origin(fake_reflector, tmp_path: Path) -> None:
    async def body() -> None:
        async with serving(fake_reflector(), tmp_path) as bench, bench.anon() as anon:
            no_origin = {k: v for k, v in bench.paired().items() if k != "Origin"}
            status, _ = await first_line(anon, "/api/events", headers=no_origin)
            assert status == 403
            status, _ = await first_line(
                anon, "/api/events", headers={**no_origin, "Origin": "https://evil.example.test"}
            )
            assert status == 403
            status, line = await first_line(anon, "/api/events", headers=bench.paired(), timeout=None)
            assert status == 200 and line is not None
            # Locally a read still needs no Origin.
            async with bench.local() as local:
                assert (await first_line(local, "/api/events", timeout=None))[0] == 200

    asyncio.run(body())


async def _socket(base: str, headers: dict[str, str]) -> int:
    """The HTTP status a WebSocket handshake to ``/api/ws`` gets (101 when accepted). ``Host`` is the listener's: a proxy
    header makes it public."""
    url = base.replace("http://", "ws://") + "/api/ws"
    origin = next((v for k, v in headers.items() if k.lower() == "origin"), None)
    headers = {k: v for k, v in headers.items() if k.lower() not in ("host", "origin")}
    try:
        async with connect(url, additional_headers=headers, origin=origin, open_timeout=5) as ws:
            await asyncio.wait_for(ws.recv(), 5)
            return 101
    except InvalidStatus as exc:
        return exc.response.status_code


async def _call(c: httpx.AsyncClient, method: str, template: str) -> httpx.Response | int:
    path = template
    for placeholder, value in MADE_UP.items():
        path = path.replace(placeholder, value)
    if method == "WS":
        return await _socket(str(c.base_url).rstrip("/"), dict(c.headers))
    if (method, template) == ("GET", "/api/events"):
        return (await first_line(c, path, timeout=None))[0]
    return await c.request(method, path)


def _status(r: httpx.Response | int) -> int:
    return r if isinstance(r, int) else r.status_code


def test_every_route_is_classified_for_the_public_url(fake_reflector, tmp_path: Path) -> None:
    """A new route fails here until it has a kind in ROUTES (and a row in PUBLIC_ROUTES if the web view needs it)."""

    async def check(http: dict, transmit: bool) -> None:
        async with serving(fake_reflector(), tmp_path / str(transmit), http=http) as bench:
            assert set(ROUTES) == app_routes(tmp_path / f"routes-{transmit}")
            rotate = ("POST", "/api/token/rotate")
            async with bench.public() as public:
                for (method, template), kind in sorted(ROUTES.items()):
                    if (method, template) == rotate:
                        continue  # last: it changes the cookie
                    r = await _call(public, method, template)
                    where = (method, template, transmit)
                    if kind == "static":  # no cookie needed
                        assert _status(r) not in (401, 403), where
                        async with httpx.AsyncClient(base_url=bench.base, headers=PROXIED, timeout=5) as anon:
                            assert _status(await _call(anon, method, template)) not in (401, 403), where
                    elif kind == "web" or (kind == "transmit" and transmit):
                        assert _status(r) != 403, where
                    elif kind == "transmit":
                        assert refused(r, "public_transmit"), where
                    else:
                        assert refused(r, "public_route"), where
                    if (method, template) == ("POST", "/api/tx/arm") and transmit:
                        assert (await public.post("/api/tx/disarm")).status_code == 200
                for method, path in (
                    ("HEAD", "/api/status"),
                    ("OPTIONS", "/api/status"),
                    ("POST", "/api/not-a-route"),
                    ("DELETE", "/api/not-a-route"),
                    ("POST", "/api/tx/arm/"),
                    ("GET", "/api/status/"),
                    ("GET", "/api/recordings/a/b/c/d"),
                ):
                    r = await public.request(method, path)
                    assert r.status_code == 403, (method, path)
                    assert method == "HEAD" or refused(r, "public_route"), (method, path)
                assert (await public.post(rotate[1])).status_code == 204
            assert bench.streams() == []

    async def body() -> None:
        await check({"public_url": f"{BASE}/"}, transmit=False)
        await check({"public_url": f"{BASE}/", "public_allow_transmit": True}, transmit=True)

    asyncio.run(body())


# The writes that arm or can lead to a send.
TRANSMITS = [
    ("POST", "/api/tx/arm", None),
    ("POST", "/api/tx/arm", {"minutes": 1, "public_ok": ["reflector.example.test"]}),
    ("POST", "/api/sends", {"clip": CLIP}),
    ("PUT", "/api/echo", {"enabled": True}),
    ("PUT", "/api/echo", {"sources": ["AB1CD"]}),
    ("PUT", "/api/echo", {"enabled": False, "delay_s": 1}),
    ("PUT", "/api/echo", {}),
]


def test_public_requests_cannot_arm_or_send(fake_reflector, tmp_path: Path) -> None:
    async def body() -> None:
        async with serving(fake_reflector(), tmp_path) as bench:
            await wait_until(lambda: bench.fake.clients)
            cookie = f"m17bench={cookie_for(bench.token)}"
            # A proxy that forgot to set Host sends the listener's own: its other headers still make the request public.
            forgot = {"X-Forwarded-Proto": "https", "Cookie": cookie, "Origin": ORIGIN}
            cloudflare = {"Cf-Connecting-Ip": "192.0.2.1", "Cookie": cookie, "Origin": ORIGIN}
            async with bench.local() as local, bench.anon() as anon:
                for headers in (bench.paired(), forgot, cloudflare):
                    for method, path, data in TRANSMITS:
                        r = await anon.request(method, path, json=data, headers=headers)
                        assert refused(r, "public_transmit"), (method, path, data, headers, r.text)
                    status = (await local.get("/api/status")).json()
                    assert status["tx"]["armed"] is False and status["echo"]["enabled"] is False
                    assert status["tx"]["public_ok"] == [] and status["echo"]["sources"] == []
                # Without the cookie it is still 401, not a hint about what is refused.
                assert (await anon.post("/api/tx/arm", headers=PROXIED)).status_code == 401

                # Armed from the computer itself: the public URL still cannot send, or move or start a link.
                assert (await local.post("/api/tx/arm")).status_code == 200
                async with bench.public() as public:
                    for method, path, data in TRANSMITS:
                        r = await public.request(method, path, json=data)
                        assert refused(r, "public_transmit"), (method, path, data)
                    new = {"host": "127.0.0.1", "port": 9, "module": "A"}
                    assert refused(await public.post("/api/links", json=new), "public_transmit")
                    assert refused(await public.put("/api/links/m17-tst", json={"module": "A"}), "public_transmit")
                    assert refused(await public.post("/api/links/m17-tst/up"), "public_transmit")
                    assert (await public.put("/api/links/m17-tst/capture", json={"on": False})).status_code == 200
                    assert (await public.post("/api/links/m17-tst/down")).status_code == 200
                    r = await public.put("/api/links/m17-tst/capture", json={"on": True})
                    assert refused(r, "public_transmit")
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


def test_public_allow_transmit_arms_and_sends_to_the_loopback_fake(fake_reflector, tmp_path: Path) -> None:
    async def body() -> None:
        http = {"public_url": BASE, "public_allow_transmit": True}
        async with serving(fake_reflector(), tmp_path, http=http) as bench, bench.public() as public:
            await wait_until(lambda: bench.fake.clients)
            assert (await public.put("/api/echo", json={"delay_s": 1})).status_code == 200
            r = await public.post("/api/tx/arm", json={"minutes": 1})
            assert r.status_code == 200 and r.json()["armed"] is True
            await talking(public)
            r = await public.post("/api/sends", json={"clip": CLIP})
            assert r.status_code == 202, r.text
            await wait_until(lambda: any(d[:4] == b"M17 " for d in bench.streams()), timeout=10)
            assert not any(d[:4] == b"M17P" for d in bench.streams())
            assert (await public.post("/api/tx/stop")).status_code == 200
            assert (await public.post("/api/tx/disarm")).status_code == 200
            assert "arming and sending from there: ALLOWED" in bench.out.getvalue()

    asyncio.run(body())


def test_status_reports_access_for_the_asking_request(fake_reflector, tmp_path: Path) -> None:
    async def body() -> None:
        async with (
            serving(fake_reflector(), tmp_path / "off") as bench,
            bench.local() as local,
            bench.public() as public,
        ):
            assert (await local.get("/api/status")).json()["access"] == {
                "public": False,
                "transmit": True,
                "auth": "token",
            }
            assert (await public.get("/api/status")).json()["access"] == {
                "public": True,
                "transmit": False,
                "auth": "token",
            }
        http = {"public_url": BASE, "public_allow_transmit": True}
        async with serving(fake_reflector(), tmp_path / "on", http=http) as bench, bench.public() as public:
            assert (await public.get("/api/status")).json()["access"]["transmit"] is True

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


def test_without_a_public_url_nothing_changes(fake_reflector, tmp_path: Path) -> None:
    async def body() -> None:
        async with serving(fake_reflector(), tmp_path, http={}) as bench:
            async with bench.public() as public:
                assert (await public.get("/api/status")).status_code == 400
            async with bench.local() as local:
                r = await local.post("/api/tx/arm", headers={"X-Forwarded-For": "192.0.2.1"})
                assert r.status_code == 200
                r = await local.get("/api/status", headers={"X-Forwarded-Proto": "https"})
                assert r.json()["access"] == {"public": False, "transmit": True, "auth": "token"}
                assert (await local.get("/api/pair")).json()["url"].startswith("http://127.0.0.1:")
                await local.post("/api/tx/disarm")

    asyncio.run(body())


class _Tokens:
    def current(self) -> str:
        return "0" * 32


def test_websocket_host_origin_and_allow_list_on_the_public_url() -> None:
    async def echo(scope, receive, send) -> None:
        if scope["type"] != "websocket":
            return await PlainTextResponse("ok")(scope, receive, send)
        ws = WebSocket(scope, receive, send)
        await ws.accept()
        await ws.send_text("ok")
        await ws.close()

    app = AuthMiddleware(echo, bind="127.0.0.1", tokens=_Tokens(), public_url=f"{BASE}/")
    client = TestClient(app)
    paired = {"host": HOST, "cookie": f"m17bench={cookie_for('0' * 32)}"}
    listed = "/api/events"  # any GET row of PUBLIC_ROUTES: a WebSocket is matched as GET
    with client.websocket_connect(listed, headers={**paired, "origin": ORIGIN}) as ws:
        assert ws.receive_text() == "ok"
    for path, headers in (
        (listed, {**paired, "origin": "https://evil.example.test"}),
        (listed, {**paired, "origin": f"http://{HOST}"}),
        (listed, {**paired, "host": "evil.example.test", "origin": "https://evil.example.test"}),
        (listed, {"host": HOST, "origin": ORIGIN}),
        ("/ws", {**paired, "origin": ORIGIN}),  # not on the allow-list
    ):
        with pytest.raises(WebSocketDisconnect), client.websocket_connect(path, headers=headers) as ws:
            ws.receive_text()


def test_the_apps_own_redirects_stay_under_the_base_path() -> None:
    async def app(scope, receive, send) -> None:
        await RedirectResponse(f"http://{HOST}/api/status")(scope, receive, send)

    client = TestClient(AuthMiddleware(app, bind="127.0.0.1", tokens=_Tokens(), public_url=f"{BASE}/"))
    headers = {"host": HOST, "cookie": f"m17bench={cookie_for('0' * 32)}"}
    r = client.get("/api/status", headers=headers, follow_redirects=False)
    assert r.status_code == 307 and r.headers["location"] == f"{BASE}/api/status"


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
