"""Browser tests: a real bench in a background thread, linked to the loopback fake reflector, and Chromium driving the
page through Playwright's sync API (the pattern of the owner's mm9pdy-sdr-workbench ``tests/e2e/conftest.py``).

Fixtures later screens use:

- ``bench``: the bench on ``http://127.0.0.1:<port>/`` (``base_url``, ``token``, ``fake``, ``pair_url``, ``api()``,
  ``play()``, ``recording_dir()``).
- ``prefixed_bench``: the same, and the same app also served at ``https://m17.example.test:<port>/m17/`` through
  ``PrefixShim`` (what the owner's nginx does); ``public_base`` and ``pair_url`` are that public URL. For one that may
  arm and send from there, start ``Bench(tmp_path, prefixed=True, public_transmit=True)`` in the test. With
  ``cloudflare=True`` the public URL is in ``http.auth: "cloudflare"`` mode: the shim adds a
  ``Cf-Access-Jwt-Assertion`` signed by a key made in the test, served by a fake key fetcher (``cf_keys``).
- ``page_at``: ``page_at("phone" | "desktop" | (w, h))`` opens a page in a fresh browser context; on a failure each
  page's screenshot and trace go to ``test-results/``.

The browser only ever opens 127.0.0.1, or ``m17.example.test``, which a Chromium flag maps to 127.0.0.1.
``M17BENCH_E2E_CHANNEL=chrome`` uses the installed Google Chrome instead of Playwright's Chromium. Without the
``e2e`` extra installed the browser tests are not collected (``scripts/e2e.sh`` checks for it first).
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import socket
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import Future
from dataclasses import replace
from pathlib import Path

import httpx
import jwt
import pytest
import uvicorn
from cryptography.hazmat.primitives.asymmetric import rsa
from e2e._proxy import PREFIX, PUBLIC_HOST, PrefixShim, self_signed
from loopback.fake_reflector import FakeReflector
from server._server_helpers import write_config
from streams._streams_helpers import LSD, packet

from m17bench.config import HttpAuth, load_config, normalise_public_url
from m17bench.daemon import Daemon
from m17bench.protocol.address import encode_callsign
from m17bench.secret import TokenSource
from m17bench.server.app import create_app
from m17bench.server.cloudflare import AccessVerifier
from m17bench.store import RecordingStore
from m17bench.tx import TxLimits

try:
    from playwright.sync_api import Browser, BrowserContext, Page, sync_playwright
except ImportError:  # the gate's environment has no `e2e` extra: leave the browser tests out of its collection
    collect_ignore_glob = ["test_*.py"]

CF_TEAM = "benchteam"
CF_AUD = "e2e" * 20
RESULTS = Path(__file__).resolve().parents[2] / "test-results"
VIEWPORTS = {"phone": (375, 812), "desktop": (1280, 800)}
FAST = TxLimits(spacing_s=0.3, busy_quiet_s=0.2, busy_wait_s=0.6)


def until(predicate: Callable[[], object], timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("condition not met in time")
        time.sleep(0.02)


def stream_datagrams(sid: int, frames: int, drop: tuple[int, ...] = (), src: str = "N0CALL") -> list[bytes]:
    """``frames`` stream frames from ``src`` (the last with the end bit), then a 0x8000 trailer; the frame numbers in
    ``drop`` are left out."""
    lsd = replace(LSD, src=encode_callsign(src))
    out = [packet(i if i < frames - 1 else i | 0x8000, sid=sid, lsd=lsd) for i in range(frames) if i not in drop]
    return [p.to_bytes() for p in out] + [packet(0x8000, sid=sid, lsd=lsd).to_bytes()]


def _listen() -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", 0))
    return sock


class Bench:
    """One daemon and one app on its own event loop in a thread. Served directly on ``127.0.0.1:<port>``; with
    ``prefixed`` also on ``127.0.0.1:<port2>`` behind ``PrefixShim`` over HTTPS, the app's ``public_url`` being
    ``https://m17.example.test:<port2>/m17/``."""

    def __init__(
        self,
        tmp_path: Path,
        *,
        prefixed: bool = False,
        tx_limits: TxLimits = FAST,
        public_transmit: bool = False,
        cloudflare: bool = False,
    ) -> None:
        self.tmp_path = tmp_path
        self.cloudflare = cloudflare
        self.cf_keys: list[str] = []  # the URLs the fake key fetcher was asked for
        self.prefixed = prefixed
        self.public_transmit = public_transmit
        self.tx_limits = tx_limits
        self.data = tmp_path / "data"
        self.config = tmp_path / "config.json"
        self.fake = FakeReflector(ping_s=0.5)
        self.loop: asyncio.AbstractEventLoop | None = None
        self.error: BaseException | None = None
        self.port = 0
        self.token = ""
        self.public_port = 0
        self.public_base: str | None = None
        self._ready = threading.Event()
        self._stop: asyncio.Event | None = None
        self._thread = threading.Thread(target=self._run, name="e2e-bench", daemon=True)

    # -- running ----------------------------------------------------------------------------------------------------

    def _run(self) -> None:
        try:
            asyncio.run(self._main())
        except BaseException as exc:  # noqa: BLE001 - surfaced by start()
            self.error = exc
        finally:
            self._ready.set()

    async def _main(self) -> None:
        self.loop, self._stop = asyncio.get_running_loop(), asyncio.Event()
        host, fake_port = await self.fake.start()
        try:
            write_config(self.config, self.data, host, fake_port)
            direct = _listen()
            self.port = direct.getsockname()[1]
            public = _listen() if self.prefixed else None
            public_url = None
            if public is not None:
                self.public_port = public.getsockname()[1]
                public_url = normalise_public_url(f"https://{PUBLIC_HOST}:{self.public_port}{PREFIX}/")
                self.public_base = public_url
            tokens = TokenSource(self.data)
            self.data.mkdir(mode=0o700, parents=True, exist_ok=True)
            self.token = tokens.current()
            daemon = Daemon(
                load_config(self.config), config_path=self.config, data_dir=self.data, tx_limits=self.tx_limits
            )
            auth, verifier, add = HttpAuth(), None, None
            if self.cloudflare:
                auth = HttpAuth(mode="cloudflare", team=CF_TEAM, aud=CF_AUD)
                verifier, add = self._cloudflare()
            app = create_app(
                daemon,
                bind="127.0.0.1",
                tokens=tokens,
                port=self.port,
                public_url=public_url,
                public_transmit=self.public_transmit,
                auth=auth,
                verifier=verifier,
            )
            common = {
                "access_log": False,
                "log_level": "warning",
                "proxy_headers": False,
                "timeout_graceful_shutdown": 2,
            }
            servers = [uvicorn.Server(uvicorn.Config(app, lifespan="on", **common))]
            sockets = [direct]
            if public is not None:
                cert, key = self_signed(PUBLIC_HOST, self.tmp_path / "proxy")
                shim = PrefixShim(app, PREFIX, add=add)
                config = uvicorn.Config(shim, lifespan="off", ssl_certfile=str(cert), ssl_keyfile=str(key), **common)
                servers.append(uvicorn.Server(config))
                sockets.append(public)
            tasks = [asyncio.create_task(s.serve(sockets=[sock])) for s, sock in zip(servers, sockets, strict=True)]
            try:
                while not all(s.started for s in servers):
                    if any(t.done() for t in tasks):
                        for t in tasks:
                            if t.done():
                                t.result()
                        raise RuntimeError("the bench did not start")
                    await asyncio.sleep(0.02)
                self._ready.set()
                await self._stop.wait()
            finally:
                daemon.events.close()  # end the live sockets so the servers can close their connections
                for s in servers:
                    s.should_exit = True
                await asyncio.gather(*tasks, return_exceptions=True)
                for sock in sockets:
                    sock.close()
        finally:
            await self.fake.stop()

    def _cloudflare(self) -> tuple[AccessVerifier, dict[str, str]]:
        """A verifier whose keys come from a fake fetcher, and the header Cloudflare Access would add."""
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        jwk = {**json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key())), "kid": "e2e", "alg": "RS256"}

        async def fetch(url: str) -> dict:
            self.cf_keys.append(url)
            return {"keys": [jwk]}

        now = int(time.time())
        claims = {"iss": f"https://{CF_TEAM}.cloudflareaccess.com", "aud": [CF_AUD], "exp": now + 3600, "iat": now}
        assertion = jwt.encode(claims, key, algorithm="RS256", headers={"kid": "e2e"})
        return AccessVerifier(CF_TEAM, CF_AUD, fetch_keys=fetch), {"Cf-Access-Jwt-Assertion": assertion}

    def start(self) -> Bench:
        self._thread.start()
        self._ready.wait(20)
        if self.error is not None or not self._ready.is_set():
            raise AssertionError(f"the bench did not start: {self.error!r}")
        until(lambda: self.fake.clients)  # linked to the fake reflector
        return self

    def stop(self) -> None:
        if self.loop is not None and self._stop is not None and self._thread.is_alive():
            self.loop.call_soon_threadsafe(self._stop.set)
        self._thread.join(15)
        assert not self._thread.is_alive(), "the bench did not stop"

    # -- what tests use ---------------------------------------------------------------------------------------------

    @property
    def base_url(self) -> str:
        """The direct (local) address, with a trailing slash."""
        return f"http://127.0.0.1:{self.port}/"

    @property
    def pair_url(self) -> str:
        """The pairing link the bench itself hands out (``GET /api/pair``): the public URL's when there is one."""
        return self.api("GET", "api/pair").json()["url"]

    def api(self, method: str, path: str, **kw) -> httpx.Response:
        """A Bearer request to the direct address (loopback, no proxy headers: local). ``path`` is relative."""
        headers = {"Authorization": f"Bearer {self.token}", **kw.pop("headers", {})}
        return httpx.request(method, self.base_url + path, headers=headers, timeout=10, **kw)

    def wait_ready_to_send(self, timeout: float = 10.0) -> None:
        """Arming relinks the link to send on: wait until it is linked again and has heard the reflector's
        designation (from its ping), as a send needs."""

        def ready() -> bool:
            [link] = self.api("GET", "api/links").json()
            status = link.get("status") or {}
            return link["state"] == "linked" and status.get("mode") == "talk" and bool(status.get("designation"))

        until(ready, timeout)

    def play(
        self, sid: int, frames: int = 20, gap_s: float = 0.04, drop: tuple[int, ...] = (), src: str = "N0CALL"
    ) -> Future:
        """Have the fake reflector send a ``frames``-frame stream from ``src`` to module T, leaving out the frame
        numbers in ``drop``; returns at once (the future completes when the last datagram has gone)."""
        assert self.loop is not None
        return asyncio.run_coroutine_threadsafe(
            self.fake.send_to_clients("T", stream_datagrams(sid, frames, drop, src), gap_s), self.loop
        )

    def recording_dir(self, rec_id: str) -> Path:
        """The folder of a recording this bench wrote."""
        return RecordingStore(self.data).path_of(rec_id)


@pytest.fixture
def bench(tmp_path: Path) -> Iterator[Bench]:
    running = Bench(tmp_path).start()
    try:
        yield running
    finally:
        running.stop()


@pytest.fixture
def prefixed_bench(tmp_path: Path) -> Iterator[Bench]:
    running = Bench(tmp_path, prefixed=True).start()
    try:
        yield running
    finally:
        running.stop()


# -- the browser ----------------------------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def browser() -> Iterator[Browser]:
    with sync_playwright() as playwright:
        instance = playwright.chromium.launch(
            channel=os.environ.get("M17BENCH_E2E_CHANNEL") or None,
            args=[f"--host-resolver-rules=MAP {PUBLIC_HOST} 127.0.0.1"],
        )
        try:
            yield instance
        finally:
            instance.close()


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo):
    report = yield
    setattr(item, f"rep_{report.when}", report)
    return report


@pytest.fixture
def page_at(browser: Browser, request: pytest.FixtureRequest) -> Iterator[Callable[..., Page]]:
    contexts: list[BrowserContext] = []

    def open_page(viewport: str | tuple[int, int] = "desktop") -> Page:
        width, height = VIEWPORTS[viewport] if isinstance(viewport, str) else viewport
        context = browser.new_context(viewport={"width": width, "height": height}, ignore_https_errors=True)
        context.tracing.start(screenshots=True, snapshots=True)
        contexts.append(context)
        return context.new_page()

    yield open_page

    report = getattr(request.node, "rep_call", None)
    failed = report is not None and report.failed
    name = re.sub(r"[^A-Za-z0-9_.-]+", "_", request.node.nodeid)
    for n, context in enumerate(contexts):
        try:
            if failed:
                RESULTS.mkdir(exist_ok=True)
                for m, page in enumerate(context.pages):
                    page.screenshot(path=RESULTS / f"{name}-{n}-{m}.png", full_page=True)
                context.tracing.stop(path=RESULTS / f"{name}-{n}.zip")
            else:
                context.tracing.stop()
        finally:
            context.close()
