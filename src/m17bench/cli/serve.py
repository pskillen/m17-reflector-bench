"""``m17bench serve``: the daemon. One process owns every reflector link and serves the HTTP API on 127.0.0.1."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import signal
import socket
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import TextIO

import uvicorn

from m17bench.cli._common import EXIT_OK, CliError, add_data_arg, config_of, data_dir_of, error
from m17bench.config import DEFAULT_HTTP_PORT
from m17bench.daemon import Daemon
from m17bench.links.base import LinkTimers
from m17bench.secret import SecretError, TokenSource
from m17bench.server.app import create_app
from m17bench.server.runtime import live_daemon, pairing_url, remove_daemon_json, write_daemon_json
from m17bench.store.paths import default_config_path

BIND = "127.0.0.1"  # loopback only until the LAN option arrives
SHUTDOWN_GRACE_S = 3


def register(subparsers: argparse._SubParsersAction) -> None:
    p = subparsers.add_parser("serve", help="run the daemon: every configured link, recording, and the HTTP API")
    add_data_arg(p)
    p.add_argument("--port", type=int, help="HTTP port on 127.0.0.1 (default: http.port in config, else 8770)")
    p.set_defaults(func=cmd_serve)


def cmd_serve(args: argparse.Namespace) -> int:
    try:
        return asyncio.run(run_serve(args))
    except CliError as exc:
        return error(str(exc))


class _Server(uvicorn.Server):
    """Uvicorn without its own signal handling: ``run_serve`` owns SIGINT/SIGTERM and stops it."""

    @contextlib.contextmanager
    def capture_signals(self) -> Iterator[None]:
        yield


def _listen(port: int) -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((BIND, port))
    except OSError as exc:
        sock.close()
        raise CliError(f"could not listen on {BIND}:{port}: {exc.strerror or exc}") from None
    return sock


async def run_serve(
    args: argparse.Namespace,
    *,
    stop: asyncio.Event | None = None,
    out: TextIO | None = None,
    timers: LinkTimers | None = None,
) -> int:
    """Serve until ``stop`` is set (SIGINT/SIGTERM set it). Raises ``CliError``."""
    out = out or sys.stdout
    config_path = Path(getattr(args, "config", None) or default_config_path())
    cfg = config_of(args)
    data_dir = data_dir_of(args, cfg)
    data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    live = live_daemon(data_dir)
    if live is not None:
        raise CliError(
            f"a daemon is already running on {data_dir} (pid {live['pid']}, port {live['port']}); "
            f"stop it first, or delete {data_dir / 'daemon.json'} if that process is not m17bench"
        )
    tokens = TokenSource(data_dir)
    try:
        token = tokens.current()
    except SecretError as exc:
        raise CliError(str(exc)) from None

    port = args.port if args.port is not None else int(cfg.http.get("port", DEFAULT_HTTP_PORT))
    sock = _listen(port)
    port = sock.getsockname()[1]
    daemon = Daemon(cfg, config_path=config_path, data_dir=data_dir, timers=timers)
    app = create_app(daemon, bind=BIND, tokens=tokens)
    server = _Server(
        uvicorn.Config(
            app,
            host=BIND,
            port=port,
            workers=1,
            proxy_headers=False,
            access_log=False,
            log_level="warning",
            lifespan="on",
            timeout_graceful_shutdown=SHUTDOWN_GRACE_S,
        )
    )

    stop = stop or asyncio.Event()
    loop = asyncio.get_running_loop()
    handled = []
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError, RuntimeError, ValueError):
            loop.add_signal_handler(sig, stop.set)
            handled.append(sig)

    task = asyncio.create_task(server.serve(sockets=[sock]), name="http")
    stopper = asyncio.create_task(stop.wait())
    try:
        while not server.started and not task.done():
            await asyncio.sleep(0.02)
        if task.done():
            task.result()  # raise what stopped the server before it started
            raise CliError("the HTTP server did not start")
        write_daemon_json(data_dir, BIND, port, started_utc=daemon.started_utc)
        print(f"m17bench serving on http://{BIND}:{port}", file=out, flush=True)
        print(f"pair a browser: {pairing_url(BIND, port, token)}", file=out, flush=True)
        await asyncio.wait({task, stopper}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        daemon.events.close()  # end the event streams so the server can close their connections
        server.should_exit = True
        with contextlib.suppress(Exception):
            await task
        stopper.cancel()
        remove_daemon_json(data_dir)
        sock.close()
        for sig in handled:
            loop.remove_signal_handler(sig)
    return EXIT_OK
