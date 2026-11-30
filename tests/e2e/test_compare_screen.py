"""Compare in Chromium: two recordings, one missing frame 5, picked in the Library and shown side by side; the A/B
audio resolves from under ``/m17/`` on the public URL and swaps at the same position."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from e2e.conftest import until
from e2e.test_library import give_audio, paired, recorded
from playwright.sync_api import expect

if TYPE_CHECKING:
    from e2e.conftest import Bench

pytestmark = pytest.mark.e2e
expect.set_options(timeout=10_000)


def test_a_missing_frame_shows_grey_in_b(bench: Bench, page_at) -> None:
    a = recorded(bench, 0x3C01, frames=30)
    b = recorded(bench, 0x3C02, frames=30, drop=(5,))
    page = page_at()
    paired(page, bench.pair_url, bench.base_url + "#/library")

    page.locator(f"[data-test=library-row][data-id='{a}']").locator("xpath=..").locator(
        "[data-test=library-pick]"
    ).check()
    expect(page.locator("[data-test=compare-bar]")).to_contain_text("Tick one more")
    page.locator(f"[data-test=library-row][data-id='{b}']").locator("xpath=..").locator(
        "[data-test=library-pick]"
    ).check()
    page.locator("[data-test=library-compare]").click()
    assert page.url.endswith(f"#/compare/{a}/{b}")
    expect(page.locator("nav.screens a[aria-current=page]")).to_have_text("Library")

    expect(page.locator("[data-test=compare-summary]")).to_contain_text("29 of 30 frames match")
    expect(page.locator("[data-test=compare-summary]")).to_contain_text("first mismatch at frame 5")
    expect(page.locator("[data-test=compare-col]")).to_have_count(30)
    column = page.locator("[data-test=compare-col][data-slot='5']")
    expect(column).to_have_attribute("data-status", "missing_b")
    expect(column.locator(".ccell.missing")).to_have_count(1)
    expect(page.locator("[data-test=compare-col][data-status=equal]")).to_have_count(29)
    column.click()
    detail = page.locator("[data-test=compare-detail]")
    expect(detail).to_contain_text("missing in B")
    expect(detail.locator(".hex")).to_have_count(1)  # A's payload; B has none

    page.locator("[data-test=align-auto]").check()
    expect(page.locator("[data-test=compare-summary]")).to_contain_text("29 of 30 frames match")


def test_compare_with_starts_from_the_recording(bench: Bench, page_at) -> None:
    a = recorded(bench, 0x3C03, frames=20)
    b = recorded(bench, 0x3C04, frames=20)
    page = page_at("phone")
    paired(page, bench.pair_url, bench.base_url + f"#/recording/{a}")
    page.locator("[data-test=rec-compare-with]").click()
    expect(page.locator("[data-test=compare-bar]")).to_contain_text(a)
    page.locator(f"[data-test=library-row][data-id='{b}']").locator("xpath=..").locator(
        "[data-test=library-pick]"
    ).check()
    page.locator("[data-test=library-compare]").click()
    expect(page.locator("[data-test=compare-summary]")).to_have_text("20 of 20 frames match")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_the_ab_audio_resolves_under_the_public_prefix(prefixed_bench: Bench, page_at) -> None:
    bench = prefixed_bench
    a = recorded(bench, 0x3C05, frames=20)
    b = recorded(bench, 0x3C06, frames=20)
    give_audio(bench, a)
    give_audio(bench, b)
    assert bench.public_base is not None
    page = page_at()
    paired(page, bench.pair_url, f"{bench.public_base}#/compare/{a}/{b}")
    for side, rec_id in (("a", a), ("b", b)):
        player = page.locator(f"[data-test=ab-{side}]")
        expect(player).to_have_count(1)
        assert (
            player.evaluate("audio => audio.src") == f"{bench.public_base}api/recordings/{rec_id}/files/audio.c2fx.wav"
        )
        until(lambda player=player: player.evaluate("audio => audio.readyState") >= 1)
        assert player.evaluate("audio => audio.error") is None
    expect(page.locator("[data-test=ab-a]")).to_be_visible()
    expect(page.locator("[data-test=ab-b]")).to_be_hidden()
    page.locator("[data-test=ab-a]").evaluate("audio => { audio.currentTime = 0.25; }")
    page.locator("[data-test=ab-swap]").click()
    expect(page.locator("[data-test=ab-current]")).to_have_text("B")
    expect(page.locator("[data-test=ab-b]")).to_be_visible()
    assert page.locator("[data-test=ab-b]").evaluate("audio => audio.currentTime") == pytest.approx(0.25, abs=0.05)
