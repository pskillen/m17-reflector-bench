"""The Send screen in Chromium, sending only to the loopback fake reflector: a send while disarmed is refused in words
and sends nothing; armed, the test clip goes out whole with the TX band up; an uploaded .c2 goes out; from ``/m17/`` on
the public URL Arm and Send are off, unless ``http.public_allow_transmit`` lets them work."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from e2e.conftest import Bench, until
from playwright.sync_api import Page, expect

from m17bench.store import ClipStore

if TYPE_CHECKING:
    from collections.abc import Iterator

pytestmark = pytest.mark.e2e
expect.set_options(timeout=10_000)


def frames_of(spec_name: str, tmp_path: Path) -> int:
    return len(ClipStore(tmp_path / "count").builtin(spec_name).payloads)


def open_send(page: Page, pair_url: str, start: str) -> None:
    page.goto(pair_url)
    expect(page.locator("[data-test=connection] .dot.open")).to_be_visible()
    page.goto(start)
    expect(page.locator("nav.screens a[aria-current=page]")).to_have_text("Send")
    expect(page.locator("[data-test=send-clip] option").first).to_be_attached()


def arm(page: Page, bench: Bench) -> None:
    page.locator("[data-test=send-arm]").click()
    expect(page.locator("[data-test=send-disarm]")).to_be_visible()
    bench.wait_ready_to_send()  # arming relinks the link to talk


def send_and_finish(page: Page) -> None:
    page.locator("[data-test=send-go]").click()
    expect(page.locator("[data-test=send-progress]")).to_have_attribute("data-outcome", "done", timeout=20_000)


@pytest.fixture
def transmit_bench(tmp_path: Path) -> Iterator[Bench]:
    running = Bench(tmp_path, prefixed=True, public_transmit=True).start()
    try:
        yield running
    finally:
        running.stop()


def test_send_while_disarmed_is_refused_and_sends_nothing(bench: Bench, page_at) -> None:
    page = page_at()
    open_send(page, bench.pair_url, bench.base_url + "#/send")
    expect(page.locator("[data-test=send-src]")).to_have_text("N0CALL")
    page.locator("[data-test=send-go]").click()
    refusal = page.locator("[data-test=send-refusal]")
    expect(refusal).to_have_text("Arm sending first.")
    expect(refusal).to_have_attribute("data-code", "disarmed")
    assert bench.fake.count(b"M17 ") == 0


def test_arm_and_send_the_test_clip(bench: Bench, page_at, tmp_path: Path) -> None:
    page = page_at()
    open_send(page, bench.pair_url, bench.base_url + "#/send?clip=builtin:test_transmission")
    expect(page.locator("[data-test=send-clip]")).to_have_value("builtin:test_transmission")
    arm(page, bench)
    page.locator("[data-test=send-go]").click()
    expect(page.locator("[data-test=tx-band]")).to_be_visible()
    expect(page.locator("[data-test=send-progress]")).to_have_attribute("data-outcome", "done", timeout=20_000)
    expect(page.locator("[data-test=send-progress]")).to_contain_text("done")
    assert bench.fake.count(b"M17 ") == frames_of("test_transmission", tmp_path)
    expect(page.locator("[data-test=send-progress] a")).to_have_count(1)  # the recording of what we sent


def test_upload_a_c2_and_send_it(bench: Bench, page_at, tmp_path: Path) -> None:
    page = page_at()
    c2 = tmp_path / "my-take.c2"
    c2.write_bytes(b"".join(ClipStore(tmp_path / "src").builtin("tone").payloads)[: 16 * 12])  # 12 payloads
    open_send(page, bench.pair_url, bench.base_url + "#/send")
    page.locator("[data-test=send-upload]").set_input_files(str(c2))
    clip = page.locator("[data-test=send-clip]")
    expect(clip.locator("option:checked")).to_contain_text("my-take")
    arm(page, bench)
    send_and_finish(page)
    assert bench.fake.count(b"M17 ") == 12


def test_from_the_public_url_arm_and_send_are_off(prefixed_bench: Bench, page_at) -> None:
    bench = prefixed_bench
    page = page_at()
    open_send(page, bench.pair_url, f"{bench.public_base}#/send")
    expect(page.locator("[data-test=send-public]")).to_have_text(
        "Sending from the public URL is off (http.public_allow_transmit)."
    )
    expect(page.locator("[data-test=send-arm]")).to_be_disabled()
    expect(page.locator("[data-test=send-go]")).to_be_disabled()
    expect(page.locator("[data-test=send-upload]")).to_be_enabled()  # the rest works
    assert bench.fake.count(b"M17 ") == 0


def test_from_the_public_url_with_public_transmit(transmit_bench: Bench, page_at, tmp_path: Path) -> None:
    bench = transmit_bench
    page = page_at()
    open_send(page, bench.pair_url, f"{bench.public_base}#/send")
    expect(page.locator("[data-test=send-public]")).to_have_count(0)
    arm(page, bench)
    send_and_finish(page)
    until(lambda: bench.fake.count(b"M17 ") == frames_of("test_transmission", tmp_path))


def test_send_has_no_horizontal_scroll_on_a_phone(bench: Bench, page_at) -> None:
    page = page_at("phone")
    open_send(page, bench.pair_url, bench.base_url + "#/send")
    page.locator(".send details summary").click()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
