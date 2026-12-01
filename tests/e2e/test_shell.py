"""The shell and the Live screen in Chromium: pairing, a stream heard from the fake reflector, the TX band and its Stop,
the same page under ``/m17/`` on the public URL, and no sideways scrolling on a phone or a desktop."""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import pytest
from e2e._proxy import PREFIX, PUBLIC_HOST
from playwright.sync_api import Page, expect

if TYPE_CHECKING:
    from e2e.conftest import Bench

pytestmark = pytest.mark.e2e
expect.set_options(timeout=10_000)

CLIP = "builtin:test_transmission"


def watch_events(page: Page) -> list[dict]:
    """Every message the page's live socket receives, as it arrives."""
    seen: list[dict] = []

    def on_socket(socket) -> None:
        socket.on("framereceived", lambda payload: seen.append(json.loads(payload)))

    page.on("websocket", on_socket)
    return seen


def wait_for_event(page: Page, seen: list[dict], predicate, timeout_s: float = 10.0) -> dict:
    for _ in range(int(timeout_s / 0.05)):
        found = next((event for event in seen if predicate(event)), None)
        if found is not None:
            return found
        page.wait_for_timeout(50)  # lets Playwright deliver the socket's frames
    raise AssertionError("event not seen in time")


def paired_live(page: Page, bench: Bench) -> None:
    page.goto(bench.pair_url)
    expect(page.locator("[data-test=link-card]")).to_have_attribute("data-state", "linked")
    expect(page.locator("nav.screens a[aria-current=page]")).to_have_text("Live")


def stop_a_send(page: Page, bench: Bench, seen: list[dict]) -> None:
    """Arm (Bearer, on loopback), send the test clip three times, and stop it with the TX band's button."""
    assert bench.api("POST", "api/tx/arm", json={"minutes": 5}).status_code == 200
    bench.wait_ready_to_send()
    started = bench.api("POST", "api/sends", json={"clip": CLIP, "repeat": 3})
    assert started.status_code == 202, started.text
    send = started.json()["send"]
    band = page.locator("[data-test=tx-band]")
    expect(band).to_be_visible()
    page.locator("[data-test=tx-stop]").click()
    expect(band).to_be_hidden()
    done = wait_for_event(page, seen, lambda e: e.get("type") == "send_finished" and e.get("send") == send)
    assert done["outcome"] == "stopped"
    assert bench.fake.count(b"M17 ") > 0  # the fake reflector heard it


def test_unpaired_shows_not_paired_and_the_pairing_link_lands_on_live(bench: Bench, page_at) -> None:
    page = page_at()
    page.goto(bench.base_url)
    expect(page.locator("[data-test=not-paired]")).to_be_visible()
    paired_live(page, bench)
    expect(page.locator("[data-test=not-paired]")).to_have_count(0)
    assert urlsplit(page.url).query == ""  # the token is gone from the address bar


def test_a_stream_shows_while_received_then_in_activity(bench: Bench, page_at) -> None:
    page = page_at()
    paired_live(page, bench)
    expect(page.locator("[data-test=connection] .dot.open")).to_be_visible()
    playing = bench.play(0x1234, frames=20, gap_s=0.1)
    card = page.locator("[data-test=receiving-card]")
    expect(card).to_be_visible()
    expect(card).to_contain_text("N0CALL")
    playing.result(10)
    row = page.locator("[data-test=activity-row]")
    expect(row).to_have_count(1)
    expect(row).to_contain_text("N0CALL")
    expect(row).to_contain_text("20 frames")
    expect(card).to_have_count(0)


def test_the_tx_band_shows_a_send_and_stop_ends_it(bench: Bench, page_at) -> None:
    page = page_at()
    seen = watch_events(page)
    paired_live(page, bench)
    stop_a_send(page, bench, seen)


def test_under_the_public_url_behind_a_path_prefix(prefixed_bench: Bench, page_at) -> None:
    bench = prefixed_bench
    page = page_at()
    requests: list[str] = []
    page.on("request", lambda request: requests.append(request.url))
    sockets: list[str] = []
    page.on("websocket", lambda socket: sockets.append(socket.url))
    seen = watch_events(page)

    pair_url = bench.pair_url
    assert pair_url == f"https://{PUBLIC_HOST}:{bench.public_port}{PREFIX}/?t={bench.token}"
    paired_live(page, bench)
    assert urlsplit(page.url).path == f"{PREFIX}/"
    page.goto(f"https://{PUBLIC_HOST}:{bench.public_port}{PREFIX}/#/live")
    expect(page.locator("[data-test=connection] .dot.open")).to_be_visible()
    expect(page.locator("[data-test=link-card]")).to_have_attribute("data-state", "linked")

    # The page stays under the prefix: every request, and the live socket.
    assert sockets and requests
    for url in requests + sockets:
        parts = urlsplit(url)
        assert parts.hostname == PUBLIC_HOST and parts.path.startswith(f"{PREFIX}/"), url

    [cookie] = page.context.cookies()
    assert cookie["name"] == "m17bench" and cookie["secure"] and cookie["path"] == f"{PREFIX}/"
    assert cookie["httpOnly"] and cookie["sameSite"] == "Strict"

    # No sending from here: Live says so and offers no arming.
    hello = wait_for_event(page, seen, lambda e: e.get("type") == "hello")
    assert hello["status"]["access"] == {"public": True, "transmit": False, "auth": "token"}
    expect(page.get_by_text("Sending is off for this address.")).to_be_visible()
    expect(page.get_by_role("button", name=re.compile(r"^Arm", re.IGNORECASE))).to_have_count(0)

    # Stop is always allowed, here too.
    stop_a_send(page, bench, seen)


@pytest.mark.parametrize("viewport", ["phone", "desktop"])
def test_live_has_no_horizontal_scroll(bench: Bench, page_at, viewport: str) -> None:
    page = page_at(viewport)
    paired_live(page, bench)
    bench.play(0x2345, frames=20, gap_s=0.02).result(10)
    expect(page.locator("[data-test=activity-row]")).to_have_count(1)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_cloudflare_mode_on_the_public_url_needs_no_pairing(tmp_path, page_at) -> None:
    from e2e.conftest import Bench

    bench = Bench(tmp_path, prefixed=True, cloudflare=True).start()
    try:
        page = page_at()
        seen = watch_events(page)
        page.goto(f"{bench.public_base}#/live")  # no pairing link, no cookie: the gateway's header is enough
        expect(page.locator("[data-test=connection] .dot.open")).to_be_visible()
        expect(page.locator("[data-test=link-card]")).to_have_attribute("data-state", "linked")
        expect(page.locator("[data-test=not-paired]")).to_have_count(0)
        assert page.context.cookies() == []
        hello = wait_for_event(page, seen, lambda e: e.get("type") == "hello")
        assert hello["status"]["access"] == {"public": True, "transmit": False, "auth": "cloudflare"}
        assert bench.cf_keys == ["https://benchteam.cloudflareaccess.com/cdn-cgi/access/certs"]

        # Settings: no pairing prompt here, and rotating the token says it only touches local browsers and scripts.
        page.goto(f"{bench.public_base}#/settings")
        expect(page.locator("[data-test=gateway-sign-in]")).to_contain_text("Cloudflare Access signs you in here")
        expect(page.locator("[data-test=pair-show]")).to_have_count(0)
        page.locator("[data-test=token-rotate]").click()
        expect(page.get_by_text("This only affects local browsers and scripts")).to_be_visible()
        page.locator("[data-test=token-rotate-confirm]").click()
        expect(page.locator("[data-test=token-rotate]")).to_be_visible()
        expect(page.locator("[data-test=not-paired]")).to_have_count(0)
        expect(page.locator("[data-test=signed-out]")).to_have_count(0)

        # The listen address still needs pairing.
        local = page_at()
        local.goto(bench.base_url)
        expect(local.locator("[data-test=not-paired]")).to_be_visible()
    finally:
        bench.stop()
