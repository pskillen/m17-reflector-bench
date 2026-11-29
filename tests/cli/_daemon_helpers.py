"""A daemon served for real in a background thread (its own event loop), linked to a loopback fake reflector, so
the synchronous CLI client can be tested against it."""

from __future__ import annotations

import asyncio
import io
import json
import threading
import time
from collections.abc import Callable
from pathlib import Path

from loopback.fake_reflector import FakeReflector
from server._server_helpers import datagrams, write_config

from m17bench.cli import build_parser
from m17bench.cli.serve import run_serve
from m17bench.server.runtime import read_daemon_json
from m17bench.tx import TxLimits


def until(predicate: Callable[[], object], timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("condition not met in time")
        time.sleep(0.02)


class RunningDaemon:
    def __init__(
        self,
        tmp_path: Path,
        *,
        serve_args: tuple[str, ...] = (),
        top: dict | None = None,
        linked: bool = True,
        fake: dict | None = None,
        tx_limits: TxLimits | None = None,
        **link,
    ) -> None:
        """``top`` overrides top-level config keys (a value of None removes the key); ``linked`` waits for the link;
        ``fake`` is passed to the fake reflector, ``tx_limits`` to the daemon's guard."""
        self.serve_args = serve_args
        self.top = top or {}
        self.linked = linked
        self.data = tmp_path / "data"
        self.config = tmp_path / "config.json"
        self.fake = FakeReflector(**(fake or {}))
        self.tx_limits = tx_limits
        self.link = link
        self.loop: asyncio.AbstractEventLoop | None = None
        self._stop: asyncio.Event | None = None
        self.result: object = None
        self.fake_port = 0
        self._thread = threading.Thread(target=lambda: asyncio.run(self._main()), name="daemon", daemon=True)

    async def _main(self) -> None:
        host, self.fake_port = await self.fake.start()
        write_config(self.config, self.data, host, self.fake_port, **self.link)
        if self.top:
            raw = json.loads(self.config.read_text())
            raw.update(self.top)
            self.config.write_text(json.dumps({k: v for k, v in raw.items() if v is not None}))
        args = build_parser().parse_args(
            ["--config", str(self.config), "serve", "--data", str(self.data), "--port", "0", *self.serve_args]
        )
        self.loop, self._stop = asyncio.get_running_loop(), asyncio.Event()
        try:
            self.result = await run_serve(args, stop=self._stop, out=io.StringIO(), tx_limits=self.tx_limits)
        except Exception as exc:  # noqa: BLE001 - surfaced by start()
            self.result = exc
        finally:
            await self.fake.stop()

    def start(self) -> RunningDaemon:
        self._thread.start()
        until(lambda: read_daemon_json(self.data) is not None or not self._thread.is_alive())
        assert read_daemon_json(self.data) is not None, self.result
        if self.linked:
            until(lambda: self.fake.clients)
        return self

    def argv(self, *words: str) -> list[str]:
        """``m17bench --config C <words> --data D``."""
        return ["--config", str(self.config), *words, "--data", str(self.data)]

    def send(self, sid: int, gap_s: float = 0.002, **kw) -> None:
        """Have the fake reflector send a 78-frame stream to module T, and wait until it has gone out."""
        assert self.loop is not None
        future = asyncio.run_coroutine_threadsafe(
            self.fake.send_to_clients("T", datagrams(sid, **kw), gap_s), self.loop
        )
        future.result(10)

    def stop(self) -> None:
        if self.loop is not None and self._stop is not None and self._thread.is_alive():
            self.loop.call_soon_threadsafe(self._stop.set)
        self._thread.join(10)
        assert not self._thread.is_alive()
