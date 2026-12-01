"""The web view's files (``GET /``, ``GET /assets/...``) and the read-only live socket ``GET /api/ws``, served for real
by ``m17bench serve`` on 127.0.0.1 against the loopback fake reflector. ``m17.example.test`` is never resolved."""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
from base64 import b64encode
from collections.abc import AsyncIterator
from hashlib import sha256
from pathlib import Path

import httpx
import pytest
from server._server_helpers import wait_until, write_config
from websockets.asyncio.client import connect
from websockets.exceptions import InvalidStatus

from m17bench.cli import build_parser
from m17bench.cli.serve import run_serve
from m17bench.secret import cookie_for
from m17bench.server.auth import COOKIE
from m17bench.server.runtime import read_daemon_json
from m17bench.server.static import import_map_hash, web_dir

IMPORT_MAP = '\n  {"imports": {"preact": "./assets/vendor/preact.mjs"}}\n  '
PAGE = (
    '<!doctype html><html><head><script type="importmap">'
    + IMPORT_MAP
    + '</script><script type="module" src="assets/app.js"></script></head><body></body></html>'
)
PUBLIC_ORIGIN = "https://m17.example.test"


@pytest.fixture(autouse=True)
def no_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    monkeypatch.delenv("M17BENCH_C2FX_CLI", raising=False)


@pytest.fixture
def web(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A small web directory in place of the checkout's, through ``M17BENCH_WEB_DIR``."""
    root = tmp_path / "web"
    (root / "vendor").mkdir(parents=True)
    (root / "index.html").write_text(PAGE)
    (root / "app.js").write_text('console.log("m17bench");\n')
    (root / "vendor" / "preact.mjs").write_text("export const h = 1;\n")
    (tmp_path / "secret.txt").write_text("outside the web directory\n")
    monkeypatch.setenv("M17BENCH_WEB_DIR", str(root))
    return root


class Bench:
    def __init__(self, fake, base: str, token: str) -> None:
        self.fake, self.base, self.token = fake, base, token
        self.port = int(base.rsplit(":", 1)[1])

    def anon(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(base_url=self.base, timeout=5)

    def bearer(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(base_url=self.base, headers={"Authorization": f"Bearer {self.token}"}, timeout=5)

    def cookie(self) -> str:
        return f"{COOKIE}={cookie_for(self.token)}"

    def ws(self, path: str = "api/ws", **headers: str):
        return connect(f"ws://127.0.0.1:{self.port}/{path}", additional_headers=headers, open_timeout=5)


@contextlib.asynccontextmanager
async def serving(fake, tmp_path: Path, http: dict | None = None, **link) -> AsyncIterator[Bench]:
    host, port = await fake.start()
    data = tmp_path / "data"
    config = write_config(tmp_path / "config.json", data, host, port, **link)
    if http is not None:
        raw = json.loads(config.read_text())
        raw["http"] = http
        config.write_text(json.dumps(raw))
    args = build_parser().parse_args(["--config", str(config), "serve", "--data", str(data), "--port", "0"])
    stop = asyncio.Event()
    task = asyncio.create_task(run_serve(args, stop=stop, out=io.StringIO()))
    try:
        await wait_until(lambda: read_daemon_json(data) is not None or task.done())
        state = read_daemon_json(data)
        assert state is not None, task.result()
        token = (data / "secret").read_text().strip()
        yield Bench(fake, f"http://127.0.0.1:{state['port']}", token)
    finally:
        stop.set()
        await task
        await fake.stop()


async def _next(ws, kind: str) -> dict:
    """The next message of type ``kind``, skipping others."""
    while True:
        message = json.loads(await asyncio.wait_for(ws.recv(), 5))
        if message["type"] == kind:
            return message


def test_the_page_and_assets_need_no_token_and_carry_the_import_map_hash(fake_reflector, tmp_path, web) -> None:
    async def body() -> None:
        async with serving(fake_reflector(), tmp_path, enabled=False) as bench, bench.anon() as anon:
            digest = b64encode(sha256(IMPORT_MAP.encode()).digest()).decode()
            assert import_map_hash(web) == f"'sha256-{digest}'"
            r = await anon.get("/")
            assert r.status_code == 200 and r.text == PAGE
            assert r.headers["cache-control"] == "no-cache"
            assert f"script-src 'self' 'sha256-{digest}';" in r.headers["content-security-policy"]
            r = await anon.get("/api/status")
            assert r.status_code == 401  # the API still needs the cookie
            assert f"'sha256-{digest}'" in r.headers["content-security-policy"]  # on every response

            r = await anon.get("/assets/app.js")
            assert r.status_code == 200 and "m17bench" in r.text and r.headers["cache-control"] == "no-cache"
            r = await anon.get("/assets/vendor/preact.mjs")
            assert r.status_code == 200 and r.headers["content-type"].startswith("text/javascript")
            for raw in (
                "/assets/index.html",
                "/assets/../secret.txt",
                "/assets/%2e%2e/secret.txt",
                "/assets/..%2Fsecret.txt",
                "/assets/vendor",
                "/assets/nope.js",
                "/assets/%2Fetc%2Fpasswd",
            ):
                r = await anon.get(httpx.URL(bench.base).copy_with(raw_path=raw.encode()))
                assert r.status_code in (401, 404), raw  # 401: the server resolved ".." itself, off /assets/
                assert "outside the web directory" not in r.text
            # Pairing on the page still works, and a bad token there is still refused.
            assert (await anon.get("/", params={"t": "0" * 32})).status_code == 401
            r = await anon.get("/", params={"t": bench.token})
            assert r.status_code == 200 and COOKIE in anon.cookies
            assert (await anon.get("/", headers={"Host": "evil.example.test"})).status_code == 400

    asyncio.run(body())


def test_web_dir_defaults_to_the_checkout(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("M17BENCH_WEB_DIR", raising=False)
    assert web_dir().name == "web" and (web_dir().parent / "pyproject.toml").is_file()


def test_the_live_socket_needs_the_cookie_and_origin_then_says_hello_and_streams(fake_reflector, tmp_path, web) -> None:
    async def body() -> None:
        async with serving(fake_reflector(), tmp_path, enabled=False) as bench:
            origin = f"http://127.0.0.1:{bench.port}"
            for headers in ({"Origin": origin}, {"Cookie": bench.cookie(), "Origin": "http://evil.example.test"}):
                with pytest.raises(InvalidStatus) as refused:
                    async with bench.ws(**headers):
                        pass
                assert refused.value.response.status_code in (401, 403), headers
            with pytest.raises(InvalidStatus):  # no Origin at all
                async with connect(
                    f"ws://127.0.0.1:{bench.port}/api/ws", additional_headers={"Cookie": bench.cookie()}, origin=None
                ):
                    pass

            async with bench.ws(Cookie=bench.cookie(), Origin=origin) as ws:
                hello = await _next(ws, "hello")
                status = hello["status"]
                assert status["operator_callsign"] == "N0CALL" and status["links"][0]["id"] == "m17-tst"
                assert status["access"] == {"public": False, "transmit": True, "auth": "token"}
                await ws.send(json.dumps({"type": "arm"}))  # ignored: the socket takes no commands
                async with bench.bearer() as c:
                    assert (await c.post("/api/links/m17-tst/up")).status_code == 200
                    event = await _next(ws, "link_status")
                    assert event["link"] == "m17-tst" and event["state"] in ("linking", "linked")
                    assert (await c.get("/api/status")).json()["tx"]["armed"] is False

            # ?types= filters; an unknown type is refused at the handshake.
            async with bench.ws("api/ws?types=link_status", Cookie=bench.cookie(), Origin=origin) as ws:
                assert json.loads(await asyncio.wait_for(ws.recv(), 5))["type"] == "hello"
                async with bench.bearer() as c:
                    await c.post("/api/tx/disarm")
                    await c.post("/api/links/m17-tst/down")
                message = json.loads(await asyncio.wait_for(ws.recv(), 5))
                assert message["type"] == "link_status" and message["state"] == "stopped"
            with pytest.raises(InvalidStatus) as refused:
                async with bench.ws("api/ws?types=nonsense", Cookie=bench.cookie(), Origin=origin):
                    pass
            assert refused.value.response.status_code == 403

    asyncio.run(body())


def test_the_live_socket_through_the_public_url(fake_reflector, tmp_path, web) -> None:
    async def body() -> None:
        http = {"public_url": f"{PUBLIC_ORIGIN}/m17/"}
        async with serving(fake_reflector(), tmp_path, http=http, enabled=False) as bench:
            # A proxy header makes the request public (the proxy forgot Host): the public origin is the one accepted.
            proxied = {"X-Forwarded-For": "192.0.2.1", "Cookie": bench.cookie()}
            async with bench.ws(**proxied, Origin=PUBLIC_ORIGIN) as ws:
                hello = await _next(ws, "hello")
                assert hello["status"]["access"] == {"public": True, "transmit": False, "auth": "token"}
            with pytest.raises(InvalidStatus):
                async with bench.ws(**proxied, Origin=f"http://127.0.0.1:{bench.port}"):
                    pass
            async with bench.anon() as anon:
                r = await anon.get("/", headers={"X-Forwarded-For": "192.0.2.1"})
                assert r.status_code == 200 and "importmap" in r.text  # no cookie needed for the page
                r = await anon.get("/assets/app.js", headers={"X-Forwarded-For": "192.0.2.1"})
                assert r.status_code == 200
                r = await anon.get("/assets/app.js", headers={"X-Forwarded-For": "192.0.2.1", "Authorization": "x"})
                assert r.status_code == 403 and r.json()["refusal"] == "public_bearer"

    asyncio.run(body())
