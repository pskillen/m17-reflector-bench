"""``m17bench serve``: the daemon. One process owns every reflector link and serves the HTTP API: on 127.0.0.1 by
default, or on one private LAN address with ``--lan`` (HTTPS by default there, with the bench's own CA)."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import ipaddress
import signal
import socket
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import TextIO

import uvicorn

from m17bench import tls as bench_tls
from m17bench.cli._common import EXIT_OK, CliError, add_data_arg, config_of, data_dir_of, error
from m17bench.config import DEFAULT_HTTP_PORT, ConfigError, http_auth, normalise_public_url, resolve_tls
from m17bench.daemon import Daemon
from m17bench.links.base import LinkTimers
from m17bench.secret import SecretError, TokenSource
from m17bench.server.app import create_app
from m17bench.server.runtime import (
    PLAIN_HTTP_LAN,
    BindError,
    authority_host,
    bind_address,
    live_daemon,
    pairing_url,
    public_pairing_url,
    remove_daemon_json,
    write_daemon_json,
)
from m17bench.store.paths import default_config_path
from m17bench.tx.guard import TxLimits

SHUTDOWN_GRACE_S = 3
OFF_WARNING = (
    "http.auth is off: the public URL asks for no sign-in of its own. Anything that reaches the proxy without "
    "passing Cloudflare Access gets in"
)
_SIGN_IN = {
    "token": lambda auth: f"pairing cookie (lasts {auth.cookie_days:g} days)",
    "cloudflare": lambda auth: f"Cloudflare Access ({auth.team}.cloudflareaccess.com); no pairing needed there",
    "off": lambda auth: "NONE (http.auth off); no pairing needed there",
}


def register(subparsers: argparse._SubParsersAction) -> None:
    p = subparsers.add_parser("serve", help="run the daemon: every configured link, recording, and the HTTP API")
    add_data_arg(p)
    p.add_argument(
        "--lan",
        metavar="ADDRESS",
        help="listen on one numeric private LAN (or loopback) address instead of http.bind; never every interface",
    )
    p.add_argument("--port", type=int, help=f"HTTP port (default: http.port in config, else {DEFAULT_HTTP_PORT})")
    p.add_argument(
        "--tls",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="serve HTTPS with the bench's own CA (default: http.tls in config, auto: on for a LAN address)",
    )
    p.add_argument(
        "--allow-plain-http",
        action="store_true",
        help="allow plain HTTP on a LAN address (the token crosses the network unencrypted); "
        "config: http.allow_plain_http",
    )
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


def _listen(host: str, port: int) -> socket.socket:
    sock = socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((host, port))
    except OSError as exc:
        sock.close()
        raise CliError(f"could not listen on {authority_host(host)}:{port}: {exc.strerror or exc}") from None
    return sock


async def run_serve(
    args: argparse.Namespace,
    *,
    stop: asyncio.Event | None = None,
    out: TextIO | None = None,
    timers: LinkTimers | None = None,
    tx_limits: TxLimits | None = None,
    tx_clock: Callable[[], float] | None = None,
) -> int:
    """Serve until ``stop`` is set (SIGINT/SIGTERM set it). Raises ``CliError``. ``timers``, ``tx_limits`` and
    ``tx_clock`` are for tests."""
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

    try:
        bind = str(bind_address(args.lan if args.lan is not None else str(cfg.http.get("bind", "127.0.0.1"))))
    except BindError as exc:
        raise CliError(str(exc)) from None
    try:
        public_url = normalise_public_url(cfg.http.get("public_url"))
        auth = http_auth(cfg.http)
    except ConfigError as exc:
        raise CliError(str(exc)) from None
    public_transmit = cfg.http.get("public_allow_transmit") is True
    secure = args.tls if args.tls is not None else resolve_tls(str(cfg.http.get("tls", "auto")), bind)
    if not secure and not ipaddress.ip_address(bind).is_loopback:
        if not (getattr(args, "allow_plain_http", False) or cfg.http.get("allow_plain_http") is True):
            raise CliError(f"{PLAIN_HTTP_LAN}; add --allow-plain-http to do it anyway")
        print(f"m17bench: warning: {PLAIN_HTTP_LAN}", file=sys.stderr, flush=True)
    files = None
    if secure:
        try:
            files = bench_tls.ensure(data_dir, bind)
        except (bench_tls.TlsError, OSError) as exc:
            raise CliError(str(exc)) from None

    port = args.port if args.port is not None else int(cfg.http.get("port", DEFAULT_HTTP_PORT))
    if not 0 <= port <= 65535:
        raise CliError("--port must be a number from 0 to 65535")
    sock = _listen(bind, port)
    port = sock.getsockname()[1]
    daemon = Daemon(
        cfg, config_path=config_path, data_dir=data_dir, timers=timers, tx_limits=tx_limits, tx_clock=tx_clock
    )
    app = create_app(
        daemon,
        bind=bind,
        tokens=tokens,
        tls=secure,
        port=port,
        public_url=public_url,
        public_transmit=public_transmit,
        auth=auth,
    )
    server = _Server(
        uvicorn.Config(
            app,
            host=bind,
            port=port,
            ssl_certfile=str(files.cert) if files else None,
            ssl_keyfile=str(files.key) if files else None,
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
        write_daemon_json(
            data_dir,
            bind,
            port,
            tls=secure,
            ca=files.ca if files else None,
            started_utc=daemon.started_utc,
            public_url=public_url,
            auth=auth.mode,
        )
        scheme = "https" if secure else "http"
        print(f"m17bench serving on {scheme}://{authority_host(bind)}:{port}", file=out, flush=True)
        if files:
            print(f"CA certificate (install it on the phone): {files.ca}", file=out, flush=True)
        if public_url:
            sending = "ALLOWED" if public_transmit else "refused"
            print(f"public URL {public_url}  (arming and sending from there: {sending})", file=out, flush=True)
            print(f"public URL sign-in: {_SIGN_IN[auth.mode](auth)}", file=out, flush=True)
            if auth.mode == "off":
                print(f"m17bench: WARNING: {OFF_WARNING}", file=sys.stderr, flush=True)
        # The URL carries the token: show it only to a person at a terminal, never to a log or a pipe.
        if not out.isatty():
            pair = "run m17bench pair"
        elif public_url and auth.mode == "token":
            pair = public_pairing_url(public_url, token)
        else:
            pair = pairing_url(bind, port, token, tls=secure)
        print(f"pair a browser: {pair}", file=out, flush=True)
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
