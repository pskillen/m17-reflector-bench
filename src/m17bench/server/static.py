"""The web view's files: ``GET /`` (the page) and ``GET /assets/...`` (everything else under ``web/``).

Lifted from the owner's mm9pdy-sdr-workbench (``workbench/server/routes_static.py``, commit f3c1a48), with ``/assets/``
in place of ``/static/`` and the import-map hash computed once for the CSP instead of per request. Every URL the page
uses is relative, so the bench also works under a path behind a reverse proxy.
"""

from __future__ import annotations

import os
import re
from base64 import b64encode
from hashlib import sha256
from pathlib import Path

from fastapi import APIRouter
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, Response

from m17bench.store.paths import PathError, inside

WEB_DIR_ENV = "M17BENCH_WEB_DIR"
_IMPORT_MAP = re.compile(r'<script\s+type="importmap"\s*>(.*?)</script>', re.DOTALL)
_NO_CACHE = {".html", ".js", ".mjs", ".css"}


def web_dir() -> Path:
    """``$M17BENCH_WEB_DIR``, else the packaged ``m17bench/web``, else the checkout's ``web/``."""
    override = os.environ.get(WEB_DIR_ENV)
    if override:
        return Path(override).resolve()
    source = Path(__file__).resolve()
    packaged = source.parents[1] / "web"
    checkout = source.parents[3] / "web"
    return packaged if packaged.is_dir() else checkout


def _page(root: Path) -> str | None:
    try:
        return inside(root, Path("index.html")).read_text(encoding="utf-8")
    except (OSError, PathError, RuntimeError):
        return None


def import_map_hash(root: Path | None = None) -> str | None:
    """The CSP source (``'sha256-...'``) for the page's inline import map, or None without a page or map."""
    page = _page(root or web_dir())
    match = _IMPORT_MAP.search(page) if page is not None else None
    if match is None:
        return None
    return "'sha256-" + b64encode(sha256(match[1].encode("utf-8")).digest()).decode("ascii") + "'"


def _missing() -> JSONResponse:
    return JSONResponse({"error": "not found"}, status_code=404)


def create_router(root: Path | None = None) -> APIRouter:
    """``GET /`` and ``GET /assets/{path}``, reading ``root`` (default ``web_dir()``). Neither needs a token."""
    router = APIRouter(include_in_schema=False)
    root = root or web_dir()
    page = _page(root)

    @router.get("/")
    async def index() -> Response:
        if page is None:
            return _missing()
        return HTMLResponse(page, headers={"Cache-Control": "no-cache"})

    @router.get("/assets/{path:path}")
    async def asset(path: str) -> Response:
        # The page itself is served only at /, where its import map is what the CSP allows.
        try:
            file = inside(root, Path(path))
            if file == root.resolve() / "index.html" or not file.is_file():
                return _missing()
        except (OSError, PathError, RuntimeError, ValueError):
            return _missing()
        headers = {"Cache-Control": "no-cache"} if file.suffix in _NO_CACHE else None
        media_type = "text/javascript" if file.suffix == ".mjs" else None
        return FileResponse(file, headers=headers, media_type=media_type)

    return router
