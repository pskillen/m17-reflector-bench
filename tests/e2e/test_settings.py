"""The Settings screen in Chromium, against the loopback fake reflector: a new link suffix relinks and shows on Live's
card; a link is added on module R and removed again; rotating the token leaves the page not paired until it pairs
again; no sideways scrolling on a phone or a desktop."""

from __future__ import annotations

import pytest
from e2e.conftest import Bench, until
from playwright.sync_api import Page, expect

from m17bench.protocol.packets import Control, classify
from m17bench.secret import TokenSource

pytestmark = pytest.mark.e2e
expect.set_options(timeout=10_000)


def open_settings(page: Page, bench: Bench) -> None:
    page.goto(bench.pair_url)
    expect(page.locator("[data-test=connection] .dot.open")).to_be_visible()
    page.goto(bench.base_url + "#/settings")
    expect(page.locator("nav.screens a[aria-current=page]")).to_have_text("Settings")
    expect(page.locator("[data-test=settings-callsign]")).to_be_visible()


def lstn_calls(bench: Bench) -> list[str]:
    out = []
    for data, _ in bench.fake.received:
        packet = classify(data)
        if isinstance(packet, Control) and packet.kind == "LSTN":
            out.append(packet.callsign or "")
    return out


def test_a_new_suffix_relinks_and_shows_on_the_live_card(bench: Bench, page_at) -> None:
    page = page_at()
    open_settings(page, bench)
    page.locator("[data-test=settings-callsign]").fill("N0CALL")
    page.locator("[data-test=settings-suffix]").fill("C")
    expect(page.locator("[data-test=settings-link-call]")).to_have_text("N0CALL  C", use_inner_text=True)
    page.locator("[data-test=settings-save]").click()
    expect(page.get_by_role("status").filter(has_text="Saved")).to_be_visible()
    until(lambda: "N0CALL  C" in lstn_calls(bench))
    assert bench.api("GET", "api/settings").json()["link_suffix"] == "C"

    page.locator("nav.screens a", has_text="Live").click()
    expect(page.locator("[data-test=link-card] [data-test=link-callsign]")).to_have_text("N0CALL C")


def test_a_link_is_added_and_removed(bench: Bench, page_at) -> None:
    [first] = bench.api("GET", "api/links").json()
    page = page_at()
    open_settings(page, bench)
    page.locator("[data-test=link-host]").fill(first["host"])
    page.locator("[data-test=link-port]").fill(str(first["port"]))
    page.locator("[data-test=link-module]").fill("R")
    page.locator("[data-test=link-add]").click()
    rows = page.locator("[data-test=link-row]")
    expect(rows).to_have_count(2)
    added = [link for link in bench.api("GET", "api/links").json() if link["module"] == "R"]
    assert len(added) == 1
    until(lambda: any(module == "R" for _, module in _linked(bench)))

    page.locator("nav.screens a", has_text="Live").click()
    expect(page.locator("[data-test=link-card]")).to_have_count(2)

    page.locator("nav.screens a", has_text="Settings").click()
    row = page.locator(f"[data-test=link-row][data-link='{added[0]['id']}']")
    row.locator("[data-test=link-remove]").click()
    row.locator("[data-test=link-remove-confirm]").click()
    expect(rows).to_have_count(1)
    assert [link["id"] for link in bench.api("GET", "api/links").json()] == [first["id"]]
    page.locator("nav.screens a", has_text="Live").click()
    expect(page.locator("[data-test=link-card]")).to_have_count(1)


def _linked(bench: Bench) -> list[tuple[str, str]]:
    return [(kind, module) for kind, _call, module in bench.fake.clients.values()]


def test_rotating_the_token_unpairs_until_paired_again(bench: Bench, page_at) -> None:
    page = page_at()
    open_settings(page, bench)
    page.locator("[data-test=pair-show]").click()
    expect(page.locator("[data-test=pairing]")).to_contain_text("carries your token")
    expect(page.locator("[data-test=pair-url]")).to_contain_text("?t=")
    page.locator("[data-test=token-rotate]").click()
    page.locator("[data-test=token-rotate-confirm]").click()
    expect(page.locator("[data-test=not-paired]")).to_be_visible()
    page.reload()
    expect(page.locator("[data-test=not-paired]")).to_be_visible()

    bench.token = TokenSource(bench.data).current()
    page.goto(bench.pair_url)
    expect(page.locator("[data-test=connection] .dot.open")).to_be_visible()
    expect(page.locator("[data-test=not-paired]")).to_have_count(0)


@pytest.mark.parametrize("viewport", ["phone", "desktop"])
def test_settings_has_no_horizontal_scroll(bench: Bench, page_at, viewport: str) -> None:
    page = page_at(viewport)
    open_settings(page, bench)
    page.locator("[data-test=pair-show]").click()
    expect(page.locator("[data-test=pair-url]")).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
