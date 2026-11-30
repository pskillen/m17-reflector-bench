"""The Echo screen in Chromium, replaying only to the loopback fake reflector: armed with echo on, a stream from
``N0CALL H`` (the operator is ``N0CALL``) is waited on, replayed and sent, and the fake gets it back marked
``ECHO N0CALL H``; ``AB1CD`` is not on the list; from the public URL without transmit echo turns off but not on."""

from __future__ import annotations

import pytest
from e2e.conftest import Bench, until
from playwright.sync_api import Page, expect

from m17bench.protocol.lsd import MetaTextCollector
from m17bench.protocol.packets import StreamPacket

pytestmark = pytest.mark.e2e
expect.set_options(timeout=10_000)

# Every value the Now line's data-state takes, in order, without duplicates in a row.
WATCH_STATE = """
() => {
  window.__echoStates = [];
  const note = () => {
    const el = document.querySelector("[data-test=echo-state]");
    const value = el && el.dataset.state;
    const seen = window.__echoStates;
    if (value && seen[seen.length - 1] !== value) seen.push(value);
  };
  note();
  new MutationObserver(note).observe(document.body, { subtree: true, childList: true, attributes: true });
}
"""


def open_echo(page: Page, pair_url: str, start: str) -> None:
    page.goto(pair_url)
    expect(page.locator("[data-test=connection] .dot.open")).to_be_visible()
    page.goto(start)
    expect(page.locator("nav.screens a[aria-current=page]")).to_have_text("Echo")
    expect(page.locator("[data-test=echo-toggle]")).to_be_attached()


def sent_streams(bench: Bench) -> list[StreamPacket]:
    return [StreamPacket.parse(data) for data, _ in bench.fake.received if data[:4] == b"M17 "]


def test_armed_echo_replays_a_suffixed_operator_call_and_skips_others(bench: Bench, page_at) -> None:
    page = page_at()
    open_echo(page, bench.pair_url, bench.base_url + "#/echo")
    expect(page.locator("[data-test=echo-disarmed]")).to_contain_text("Echo replies only while sending is armed")
    page.locator("[data-test=echo-arm]").click()
    expect(page.locator("[data-test=echo-disarm]")).to_be_visible()
    expect(page.locator("[data-test=echo-disarmed]")).to_have_count(0)
    bench.wait_ready_to_send()

    toggle = page.locator("[data-test=echo-toggle]")
    toggle.click()
    expect(toggle).to_be_checked()
    page.locator("[data-test=echo-delay]").fill("0.5")
    page.locator("[data-test=echo-delay]").press("Tab")
    until(lambda: bench.api("GET", "api/status").json()["echo"]["delay_s"] == 0.5)
    expect(page.locator("[data-test=echo-sources]")).to_contain_text("a call without a suffix", ignore_case=True)

    page.evaluate(WATCH_STATE)
    bench.play(0x5151, frames=20, src="N0CALL H")
    first = page.locator("[data-test=echo-recent] li").first
    expect(first).to_have_attribute("data-phase", "sent", timeout=20_000)
    expect(first).to_contain_text("N0CALL H")
    expect(page.locator("[data-test=echo-state]")).to_have_attribute("data-state", "idle")
    assert page.evaluate("window.__echoStates") == ["idle", "waiting", "replaying", "idle"]

    packets = sent_streams(bench)
    assert len(packets) == 20
    collector = MetaTextCollector()
    for p in packets:
        collector.feed(p.lsd.meta)
    assert collector.complete and collector.text == "ECHO N0CALL H"
    assert {p.lsd.src_call for p in packets} == {"N0CALL"}

    bench.play(0x6161, frames=10, src="AB1CD")
    expect(first).to_have_attribute("data-reason", "not_allowed")
    expect(first).to_contain_text("not on the list")
    expect(first).to_contain_text("AB1CD")
    assert len(sent_streams(bench)) == 20  # nothing more went out


def test_from_the_public_url_echo_turns_off_but_not_on(prefixed_bench: Bench, page_at) -> None:
    bench = prefixed_bench
    assert bench.api("PUT", "api/echo", json={"enabled": True}).json()["enabled"] is True
    page = page_at()
    open_echo(page, bench.pair_url, f"{bench.public_base}#/echo")
    expect(page.locator("[data-test=echo-public]")).to_be_visible()
    toggle = page.locator("[data-test=echo-toggle]")
    expect(toggle).to_be_checked()
    expect(toggle).to_be_enabled()
    toggle.click()
    expect(toggle).not_to_be_checked()
    expect(toggle).to_be_disabled()
    expect(page.locator("[data-test=echo-delay]")).to_be_disabled()
    assert bench.api("GET", "api/status").json()["echo"]["enabled"] is False
    assert bench.fake.count(b"M17 ") == 0


def test_echo_has_no_horizontal_scroll_on_a_phone(bench: Bench, page_at) -> None:
    page = page_at("phone")
    open_echo(page, bench.pair_url, bench.base_url + "#/echo")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
