"""Every refusal code the guard can answer with has a sentence in web/refusals.js, so the Send screen never shows a
bare code."""

from __future__ import annotations

import re
from pathlib import Path

from m17bench.server.auth import PUBLIC_REFUSALS
from m17bench.tx.guard import PACKET_REFUSED, REFUSAL_CODES

REFUSALS = Path(__file__).resolve().parents[2] / "web" / "refusals.js"


def test_every_refusal_code_has_words() -> None:
    text = REFUSALS.read_text(encoding="utf-8")
    block = text[text.index("export const REFUSAL_WORDS") :]
    listed = set(re.findall(r"^  ([a-z_]+):", block, flags=re.MULTILINE))
    expected = {*REFUSAL_CODES, PACKET_REFUSED, *PUBLIC_REFUSALS}
    assert expected <= listed, sorted(expected - listed)
