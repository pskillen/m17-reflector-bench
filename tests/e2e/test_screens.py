"""Every screen at phone and desktop size, with fake data: a screenshot each in ``test-results/screens/`` (kept by CI
as the ``screens`` artifact), no sideways scroll and no console errors."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from e2e.conftest import RESULTS
from e2e.test_library import paired, recorded
from playwright.sync_api import expect

if TYPE_CHECKING:
    from e2e.conftest import Bench

pytestmark = pytest.mark.e2e
expect.set_options(timeout=10_000)

SHOTS = RESULTS / "screens"


@pytest.mark.parametrize("size", ["phone", "desktop"])
def test_every_screen(bench: Bench, page_at, size: str) -> None:
    whole = recorded(bench, 0x3D01, frames=30)
    gappy = recorded(bench, 0x3D02, frames=30, drop=(5, 6, 20))
    screens = {  # name: (hash, something that shows once the screen has its data)
        "live": ("#/live", "[data-test=link-card]"),
        "library": ("#/library", "[data-test=library-row] >> nth=1"),
        "recording": (f"#/recording/{gappy}", "[data-test=frame-cell] >> nth=0"),
        "compare": (f"#/compare/{whole}/{gappy}", "[data-test=compare-col] >> nth=0"),
        "send": ("#/send", "[data-test=send-clip]"),
        "echo": ("#/echo", "[data-test=echo-delay]"),
        "settings": ("#/settings", "[data-test=link-row]"),
    }
    page = page_at(size)
    errors: list[str] = []
    page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
    page.on("pageerror", lambda error: errors.append(str(error)))
    paired(page, bench.pair_url, bench.base_url + "#/live")
    SHOTS.mkdir(parents=True, exist_ok=True)
    for name, (where, ready) in screens.items():
        page.goto(bench.base_url + where)
        expect(page.locator(ready)).to_be_visible()
        page.wait_for_load_state("networkidle")
        page.screenshot(path=SHOTS / f"{name}-{size}.png", full_page=True)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), f"{name} scrolls sideways"
    assert errors == []
