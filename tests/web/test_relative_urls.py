"""The web view works under a path behind a proxy only if every URL it uses is relative (AGENTS.md rule 6), and its
browser storage keys start with ``m17bench.``. These scans read ``web/`` (not ``web/vendor/``, copied byte for byte)."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

WEB = Path(__file__).resolve().parents[2] / "web"

ABSOLUTE = [
    re.compile(r"""\b(?:fetch|new\s+URL|new\s+WebSocket|EventSource|url)\(\s*["'`]/"""),
    re.compile(r"""\b(?:href|src)\s*=\s*(?:\$\{\s*)?["'`]/"""),
    re.compile(r"""["'`]/api\b"""),
    re.compile(r"""\bapi\(\s*["'`]/"""),
]
STORAGE = re.compile(r"""\b(?:localStorage|sessionStorage)\.(?:getItem|setItem|removeItem)\(\s*["'`]([^"'`]*)""")


def problems(text: str) -> list[str]:
    found = [match.group(0) for pattern in ABSOLUTE for match in pattern.finditer(text)]
    found += [f"storage key {key!r}" for key in STORAGE.findall(text) if not key.startswith("m17bench.")]
    return found


def own_files() -> list[Path]:
    return sorted(
        path
        for path in WEB.rglob("*")
        if path.suffix in {".js", ".html", ".css"} and "vendor" not in path.relative_to(WEB).parts
    )


def test_the_web_view_uses_relative_urls_only() -> None:
    files = own_files()
    assert {"index.html", "app.js", "api.js", "state.js", "styles.css"} <= {p.name for p in files}
    bad = {str(path.relative_to(WEB)): found for path in files if (found := problems(path.read_text()))}
    assert bad == {}


@pytest.mark.parametrize(
    "line",
    [
        'fetch("/api/status")',
        "new URL('/api/ws', location.href)",
        "new WebSocket(`/api/ws`)",
        'new EventSource("/api/events")',
        '<link rel="stylesheet" href="/assets/styles.css">',
        '<script src="/assets/app.js"></script>',
        "background: url('/assets/x.png')",
        'html`<a href=${"/live"}>`',
        'api("/status")',
        'const path = "/api/status";',
        'localStorage.setItem("theme", "dark")',
        "sessionStorage.getItem('bench.tab')",
    ],
)
def test_the_scan_catches(line: str) -> None:
    assert problems(line)


@pytest.mark.parametrize(
    "line",
    [
        'fetch("api/status")',
        'new URL("api/ws", location.href)',
        'href=${"#/" + id}',
        '<link rel="icon" href="assets/favicon.svg">',
        'localStorage.setItem("m17bench.tab", "live")',
        "// see docs/features/web/README.md",
    ],
)
def test_the_scan_allows(line: str) -> None:
    assert problems(line) == []


def test_the_import_map_and_module_imports_resolve() -> None:
    page = (WEB / "index.html").read_text()
    imports = json.loads(re.search(r'<script type="importmap">(.*?)</script>', page, re.DOTALL)[1])["imports"]
    for target in imports.values():
        assert target.startswith("./assets/"), target
        assert (WEB / target.removeprefix("./assets/")).is_file(), target
    for path in own_files():
        if path.suffix != ".js":
            continue
        for spec in re.findall(r"""\bfrom\s+["']([^"']+)["']""", path.read_text()):
            if spec.startswith("."):
                assert (path.parent / spec).resolve().is_file(), (path.name, spec)
            else:
                assert spec in imports, (path.name, spec)
