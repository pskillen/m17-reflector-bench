"""Helpers for daemon and API tests: a 78-frame stream, waiting, and a config pointing at a fake reflector."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from streams._streams_helpers import packet

NO_CODECS = {"c2fx_cli": None, "libcodec2": "off"}


def datagrams(sid: int, **kw) -> list[bytes]:
    """78 frames (the last with the end bit) and a 0x8000 trailer."""
    frames = [packet(i if i < 77 else i | 0x8000, sid=sid, **kw) for i in range(78)]
    return [p.to_bytes() for p in frames] + [packet(0x8000, sid=sid, **kw).to_bytes()]


async def wait_until(predicate, timeout: float = 5.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError("condition not met in time")
        await asyncio.sleep(0.02)


def write_config(path: Path, data: Path, host: str, port: int, **link) -> Path:
    raw = {
        "operator_callsign": "N0CALL",
        "data_dir": str(data),
        "codec": NO_CODECS,
        "links": [{"id": "m17-tst", "host": host, "port": port, "module": "T", **link}],
    }
    path.write_text(json.dumps(raw), encoding="utf-8")
    return path


def app_routes(tmp_path: Path) -> set[tuple[str, str]]:
    """Every route ``create_app`` serves, read from ``app.routes`` (API, static and WebSocket routes, the OpenAPI
    document): ``(METHOD, path)``, with ``"WS"`` as the method of a WebSocket. HEAD, which Starlette adds to GETs, is
    left out."""
    from fastapi.routing import APIRoute, APIWebSocketRoute
    from starlette.routing import Route

    from m17bench.config import load_config
    from m17bench.daemon import Daemon
    from m17bench.server.app import create_app

    tmp_path.mkdir(parents=True, exist_ok=True)
    config = write_config(tmp_path / "routes-config.json", tmp_path / "routes-data", "127.0.0.1", 9)
    app = create_app(Daemon(load_config(config), config_path=None, decoders=[]), manage=False)
    routes: set[tuple[str, str]] = set()

    def walk(found: list, prefix: str) -> None:
        for route in found:
            if isinstance(route, APIWebSocketRoute):
                routes.add(("WS", prefix + route.path))
            elif isinstance(route, APIRoute | Route):
                routes.update((method, prefix + route.path) for method in route.methods or () if method != "HEAD")
            elif hasattr(route, "original_router"):  # FastAPI keeps an included router as one entry
                walk(route.original_router.routes, prefix + route.include_context.prefix)
            else:
                raise AssertionError(f"an unknown kind of route: {route!r}")

    walk(app.routes, "")
    return routes
