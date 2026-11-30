"""Library and Recording in Chromium: a stream with a gap is listed with its badge, opens with its frame strip, takes a
label the Library's filter finds, and is deleted; the audio plays from under ``/m17/`` on the public URL; and the
Recording screen does not scroll sideways on a phone."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from e2e.conftest import until
from playwright.sync_api import Page, expect

from m17bench.codec.wavio import write_wav

if TYPE_CHECKING:
    from e2e.conftest import Bench

pytestmark = pytest.mark.e2e
expect.set_options(timeout=10_000)


def recorded(bench: Bench, sid: int, frames: int = 30, drop: tuple[int, ...] = ()) -> str:
    """Play a stream through the fake reflector and return the id of the recording it made."""
    bench.play(sid, frames=frames, gap_s=0.01, drop=drop).result(10)
    found: list[str] = []

    def listed() -> bool:
        cards = bench.api("GET", "api/recordings").json()["recordings"]
        found[:] = [c["id"] for c in cards if c["id"].endswith(f"{sid:04x}")]
        return bool(found)

    until(listed)
    return found[0]


def give_audio(bench: Bench, rec_id: str) -> None:
    """The e2e bench has no decoder: put a short silent WAV in the recording, as a decoder would have."""
    folder = bench.recording_dir(rec_id)
    write_wav(folder / "audio.c2fx.wav", bytes(8000))
    report = json.loads((folder / "report.json").read_text())
    report["files"]["wav"] = {"c2fx": "audio.c2fx.wav"}
    (folder / "report.json").write_text(json.dumps(report))


def paired(page: Page, pair_url: str, start: str) -> None:
    page.goto(pair_url)
    expect(page.locator("[data-test=connection] .dot.open")).to_be_visible()
    page.goto(start)


def test_a_gap_is_listed_opened_labelled_found_and_deleted(bench: Bench, page_at) -> None:
    page = page_at()
    rec_id = recorded(bench, 0x3A01, drop=(10,))
    paired(page, bench.pair_url, bench.base_url + "#/library")
    expect(page.locator("nav.screens a[aria-current=page]")).to_have_text("Library")

    row = page.locator("[data-test=library-row]")
    expect(row).to_have_count(1)
    expect(row).to_contain_text("N0CALL")
    expect(row.locator(".badge.gaps")).to_have_text("1 missing")

    row.click()
    assert page.url.endswith(f"#/recording/{rec_id}")
    cells = page.locator("[data-test=frame-cell]")
    expect(cells).to_have_count(31)  # 30 slots and the trailer
    expect(page.locator("[data-test=frame-cell][data-cls=missing]")).to_have_count(1)
    page.locator("[data-test=frame-cell][data-fn='10']").click()
    expect(page.locator("[data-test=frame-detail]")).to_contain_text("missing")
    expect(page.locator("[data-test=rec-verdict]")).to_contain_text("1 frame missing: 10")

    page.locator("[data-test=rec-label]").fill("bench test")
    page.locator("[data-test=rec-save]").click()
    expect(page.get_by_role("status").filter(has_text="Saved")).to_be_visible()
    assert bench.api("GET", f"api/recordings/{rec_id}").json()["card"]["label"] == "bench test"

    page.goto(bench.base_url + "#/library")
    page.locator("[data-test=filter-label]").fill("BENCH TEST")
    expect(row).to_have_count(1)
    expect(row).to_contain_text("bench test")
    page.locator("[data-test=filter-label]").fill("no such label")
    expect(page.locator("[data-test=library-total]")).to_have_text("No recordings.")
    page.locator("[data-test=filter-label]").fill("bench")
    expect(row).to_have_count(1)

    row.click()
    page.locator("[data-test=rec-delete]").click()
    page.locator("[data-test=rec-delete-confirm]").click()
    expect(page.locator("nav.screens a[aria-current=page]")).to_have_text("Library")
    expect(row).to_have_count(0)
    assert bench.api("GET", "api/recordings").json()["total"] == 0


def test_live_rows_link_to_their_recording_and_the_library_updates_live(bench: Bench, page_at) -> None:
    page = page_at()
    paired(page, bench.pair_url, bench.base_url + "#/library")
    expect(page.locator("[data-test=library-total]")).to_have_text("No recordings.")
    rec_id = recorded(bench, 0x3A02, frames=20)
    expect(page.locator("[data-test=library-row]")).to_have_count(1)  # from recording_changed, no reload

    page.locator("nav.screens a", has_text="Live").click()
    page.locator("[data-test=activity-row] a.who").click()
    assert page.url.endswith(f"#/recording/{rec_id}")
    expect(page.locator("[data-test=rec-verdict]")).to_have_text("Whole")


def test_the_audio_plays_from_under_the_public_prefix(prefixed_bench: Bench, page_at) -> None:
    bench = prefixed_bench
    rec_id = recorded(bench, 0x3A03, frames=20)
    give_audio(bench, rec_id)
    page = page_at()
    assert bench.public_base is not None
    paired(page, bench.pair_url, f"{bench.public_base}#/recording/{rec_id}")
    player = page.locator("[data-test=rec-player]")
    expect(player).to_have_count(1)
    src = player.evaluate("audio => audio.src")
    assert src == f"{bench.public_base}api/recordings/{rec_id}/files/audio.c2fx.wav"
    # Poll from the test side: a string predicate in wait_for_function is evaluated in the page, where the CSP
    # (no unsafe-eval) blocks it.
    until(lambda: player.evaluate("audio => audio.readyState") >= 1)
    assert player.evaluate("audio => audio.error") is None
    assert player.evaluate("audio => audio.duration") > 0


def test_the_recording_screen_has_no_horizontal_scroll_on_a_phone(bench: Bench, page_at) -> None:
    rec_id = recorded(bench, 0x3A04, frames=60, drop=(7, 8, 30))
    page = page_at("phone")
    paired(page, bench.pair_url, bench.base_url + f"#/recording/{rec_id}")
    expect(page.locator("[data-test=frame-cell][data-cls=missing]")).to_have_count(3)
    page.locator("[data-test=frame-cell][data-fn='9']").click()
    expect(page.locator("[data-test=frame-detail] .hex")).to_have_count(1)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.goto(bench.base_url + "#/library")
    expect(page.locator("[data-test=library-row]")).to_have_count(1)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
