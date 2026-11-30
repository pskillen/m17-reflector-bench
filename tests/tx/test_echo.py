"""The delayed echo controller on a fake clock with a fake ``start_send``: nothing is sent anywhere."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from streams._streams_helpers import clean, corrupt, make_stream

from m17bench.config import ConfigError, default_echo, load_config, save_config
from m17bench.protocol.address import encode_callsign
from m17bench.protocol.lsd import VOICE_3200, Lsd, encode_meta_text
from m17bench.protocol.packets import StreamPacket
from m17bench.store.clips import payloads_from_stream
from m17bench.tx import Refusal
from m17bench.tx.echo import Echo, superframe_metas

META = bytes(range(1, 15))


class FakeTime:
    def __init__(self) -> None:
        self.now = 100.0
        self._waiters: list[tuple[float, asyncio.Future]] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        future = asyncio.get_running_loop().create_future()
        self._waiters.append((self.now + seconds, future))
        await future

    async def advance(self, seconds: float) -> None:
        self.now += seconds
        for due, future in list(self._waiters):
            if due <= self.now + 1e-9:
                self._waiters.remove((due, future))
                if not future.done():
                    future.set_result(None)
        for _ in range(10):
            await asyncio.sleep(0)


class Rig:
    def __init__(self, *, ours: bool = False, refuse: str | None = None, **settings) -> None:
        self.time = FakeTime()
        self.events: list[dict] = []
        self.sends: list[dict] = []
        self.ours = ours
        self.refuse = refuse
        self.settings = {**default_echo(), **settings}
        self.echo = Echo(
            self.settings,
            operator=lambda: "N0CALL",
            is_ours=lambda stream: self.ours,
            start_send=self.start_send,
            publish=self.publish,
            clock=self.time,
            sleep=self.time.sleep,
        )

    async def start_send(self, **kwargs) -> dict:
        if self.refuse:
            raise Refusal(self.refuse, "refused")
        self.sends.append(kwargs)
        return {"send": f"snd-{len(self.sends)}"}

    def publish(self, event: dict) -> dict:
        event = {**event, "utc": "2026-11-29T00:00:00.000Z"}
        self.events.append(event)
        return event

    def phases(self) -> list[tuple[str, str | None]]:
        return [(e["phase"], e.get("reason")) for e in self.events]


def stream(
    src: str = "N0CALL",
    *,
    sid: int = 0xAC2B,
    frames: int = 30,
    meta: bytes = bytes(14),
    metas: list[bytes] | None = None,
    payloads: list[bytes] | None = None,
    bad: bool = False,
):
    """A received stream; ``metas`` gives one META block per superframe (the last repeating), ``payloads`` the voice."""
    blocks = metas or [meta]
    items = []
    for i, (p, t) in enumerate(clean(len(payloads) if payloads else frames)):
        slot = min(i, (len(payloads) if payloads else frames) - 1)
        block = blocks[min(slot // 6, len(blocks) - 1)]
        lsd = Lsd(dst=0xFFFFFFFFFFFF, src=encode_callsign(src), type=VOICE_3200, meta=block)
        built = StreamPacket.build(sid, lsd, p.fn, payloads[slot] if payloads else p.payload)
        items.append((corrupt(built) if bad else built, t))
    return make_stream(items)


def run(body) -> None:
    asyncio.run(body)


def test_off_by_default_and_off_does_nothing() -> None:
    async def body() -> None:
        rig = Rig()
        assert rig.echo.status()["enabled"] is False and rig.echo.status()["state"] == "idle"
        rig.echo.on_stream_close("m17-tst", stream())
        await rig.time.advance(10)
        assert rig.events == [] and rig.sends == []

    run(body())


@pytest.mark.parametrize(
    ("kwargs", "make", "reason"),
    [
        ({}, lambda: stream("AB1CD"), "not_allowed"),
        ({"ours": True}, lambda: stream(), "ours"),
        ({"max_s": 1}, lambda: stream(frames=30), "too_long"),
        ({}, lambda: stream(bad=True), "empty"),
    ],
)
def test_each_skip_reason(kwargs: dict, make, reason: str) -> None:
    async def body() -> None:
        rig = Rig(**kwargs)
        rig.echo.update({"enabled": True})
        rig.echo.on_stream_close("m17-tst", make())
        await rig.time.advance(10)
        assert rig.phases() == [("skipped", reason)] and rig.sends == []
        assert rig.events[0]["link"] == "m17-tst" and rig.events[0]["sid"] == "ac2b"
        assert rig.echo.status()["recent"][0]["reason"] == reason

    run(body())


def test_a_stream_whose_meta_text_starts_echo_is_skipped() -> None:
    async def body() -> None:
        rig = Rig()
        rig.echo.update({"enabled": True})
        rig.echo.on_stream_close("m17-tst", stream(meta=encode_meta_text("ECHO N0CALL")[0]))
        await rig.time.advance(10)
        assert rig.phases() == [("skipped", "ours")] and rig.sends == []
        rig.echo.on_stream_close("m17-tst", stream(meta=encode_meta_text("ECHOES")[0]))  # not the marker
        rig.echo.on_stream_close("m17-tst", stream(meta=encode_meta_text("hello")[0]))
        assert rig.phases()[1:] == [("waiting", None), ("replaced", None), ("waiting", None)]

    run(body())


def test_ours_and_the_allow_list_are_checked_again_when_the_echo_fires() -> None:
    async def body() -> None:
        rig = Rig(delay_s=2.0)
        rig.echo.update({"enabled": True})
        rig.echo.on_stream_close("m17-tst", stream())
        rig.ours = True  # our own send was recorded after the copy closed
        await rig.time.advance(2.1)
        assert rig.phases() == [("waiting", None), ("skipped", "ours")] and rig.sends == []
        assert rig.echo.status()["state"] == "idle"

        rig = Rig(delay_s=2.0)
        rig.echo.update({"enabled": True, "sources": ["N0CALL"]})
        rig.echo.on_stream_close("m17-tst", stream())
        rig.echo.update({"sources": ["AB1CD"]})  # the allow-list changed while it waited
        await rig.time.advance(2.1)
        assert rig.phases() == [("waiting", None), ("skipped", "not_allowed")] and rig.sends == []

    run(body())


def test_the_delay_counts_from_the_close_and_the_payloads_are_replayed() -> None:
    async def body() -> None:
        rig = Rig(delay_s=2.0)
        rig.echo.update({"enabled": True})
        heard = stream(frames=30)
        rig.echo.on_stream_close("m17-tst", heard)
        status = rig.echo.status()
        assert status["state"] == "waiting" and status["pending"]["src"] == "N0CALL"
        assert status["pending"]["due_in_s"] == 2.0 and status["pending"]["frames"] == 30
        await rig.time.advance(1.9)
        assert rig.sends == []
        await rig.time.advance(0.1)
        [sent] = rig.sends
        assert sent["clip"] == payloads_from_stream(heard) and len(sent["clip"]) == 30
        assert sent["link"] == "m17-tst" and sent["origin"] == "echo" and sent["meta_text"] == "ECHO N0CALL"
        assert "meta" not in sent
        assert rig.phases() == [("waiting", None), ("replaying", None)]
        assert rig.events[-1]["send"] == "snd-1" and rig.echo.status()["state"] == "replaying"
        rig.echo.on_send_finished({"send": "snd-other", "outcome": "done"})
        assert rig.echo.status()["state"] == "replaying"
        rig.echo.on_send_finished({"send": "snd-1", "outcome": "done", "refusal": None, "error": None})
        assert rig.phases()[-1] == ("sent", None) and rig.events[-1]["send"] == "snd-1"
        assert rig.echo.status()["state"] == "idle"

    run(body())


def test_keep_passes_the_original_meta_and_target_overrides_the_link() -> None:
    async def body() -> None:
        rig = Rig(meta="keep", target="other")
        rig.echo.update({"enabled": True})
        rig.echo.on_stream_close("m17-tst", stream(meta=META))
        await rig.time.advance(2)
        [sent] = rig.sends
        assert sent["meta"] == [META] * 5 and "meta_text" not in sent and sent["link"] == "other"

    run(body())


def test_keep_passes_every_superframes_meta() -> None:
    blocks = [bytes([n]) * 14 for n in (1, 2, 3)]

    async def body() -> None:
        rig = Rig(meta="keep")
        rig.echo.update({"enabled": True})
        rig.echo.on_stream_close("m17-tst", stream(frames=16, metas=blocks))
        await rig.time.advance(2)
        [sent] = rig.sends
        assert sent["meta"] == blocks and len(sent["clip"]) == 16

    run(body())


def test_keep_carries_the_last_meta_over_a_missing_boundary() -> None:
    blocks = [bytes([n]) * 14 for n in (1, 2, 3)]
    heard = stream(frames=18, metas=blocks)
    heard.packets[:] = [r for r in heard.packets if r.packet.frame_number != 6]  # superframe 1's boundary is lost
    assert superframe_metas(heard) == [blocks[0], blocks[0], blocks[2]]


@pytest.mark.parametrize(
    ("sources", "src", "allowed"),
    [
        ([], "N0CALL H", True),  # the operator default is a base call
        ([], "N0CALL/P", True),
        ([], "AB1CD", False),
        (["N0CALL"], "N0CALL", True),
        (["N0CALL"], "N0CALL-7", True),
        (["AB1CD P"], "AB1CD P", True),  # a suffixed entry matches exactly
        (["AB1CD P"], "AB1CD", False),
        (["AB1CD P"], "AB1CD H", False),
        (["AB1CD"], "AB1CDE", False),
    ],
)
def test_a_base_entry_allows_its_suffixed_forms(sources: list[str], src: str, allowed: bool) -> None:
    async def body() -> None:
        rig = Rig()
        rig.echo.update({"enabled": True, "sources": sources})
        rig.echo.on_stream_close("m17-tst", stream(src))
        assert rig.phases() == [("waiting", None) if allowed else ("skipped", "not_allowed")]
        rig.echo.close()

    run(body())


def test_two_benches_sharing_an_operator_in_keep_do_not_echo_each_other() -> None:
    """Each bench counts what it accepts to send as its own (by payload), so a copy of its echo sent back by the
    other bench, with the same META and under the same operator call, is skipped as ``ours``."""

    class Bench:
        def __init__(self) -> None:
            self.rig = Rig(meta="keep", delay_s=1.0)
            self.mine: list[list[bytes]] = []
            self.rig.echo._is_ours = lambda heard: payloads_from_stream(heard) in self.mine
            self.rig.echo._start_send = self.start_send

        async def start_send(self, **kwargs) -> dict:
            self.mine.append(list(kwargs["clip"]))  # remembered when the send is accepted
            return await self.rig.start_send(**kwargs)

    async def body() -> None:
        a, b = Bench(), Bench()
        for bench in (a, b):
            bench.rig.echo.update({"enabled": True})
        # Both benches hear the same over from N0CALL H, and both echo it as N0CALL (the operator), META kept.
        original = stream("N0CALL H", sid=0x1111, metas=[META])
        for bench in (a, b):
            bench.rig.echo.on_stream_close("m17-tst", original)
            await bench.rig.time.advance(1.1)
        [from_a], [from_b] = a.rig.sends, b.rig.sends
        assert from_a["meta"] == from_b["meta"] == [META] * 5
        # Each hears the other's echo: same source, same META, a new stream id. Neither answers it.
        a.rig.echo.on_stream_close("m17-tst", stream("N0CALL", sid=0x2222, payloads=from_b["clip"], metas=[META]))
        b.rig.echo.on_stream_close("m17-tst", stream("N0CALL", sid=0x3333, payloads=from_a["clip"], metas=[META]))
        for bench in (a, b):
            await bench.rig.time.advance(1.1)
            assert len(bench.rig.sends) == 1 and bench.rig.phases()[-1] == ("skipped", "ours")

    run(body())


def test_a_newer_close_replaces_the_pending_echo() -> None:
    async def body() -> None:
        rig = Rig()
        rig.echo.update({"enabled": True})
        rig.echo.on_stream_close("m17-tst", stream(sid=0x0001))
        await rig.time.advance(1.5)
        rig.echo.on_stream_close("m17-tst", stream(sid=0x0002))
        await rig.time.advance(1.0)
        assert rig.sends == []  # due 2 s after the second close
        await rig.time.advance(1.0)
        assert len(rig.sends) == 1
        replaced = [e for e in rig.events if e["phase"] == "replaced"]
        assert [e["sid"] for e in replaced] == ["0001"]
        assert rig.events[-1]["phase"] == "replaying" and rig.events[-1]["sid"] == "0002"

    run(body())


def test_the_same_source_keying_up_again_drops_it() -> None:
    async def body() -> None:
        rig = Rig()
        rig.echo.update({"enabled": True})
        rig.echo.on_stream_close("m17-tst", stream())
        rig.echo.on_stream_open("m17-tst", "AB1CD")  # someone else: the echo stays
        assert rig.echo.status()["state"] == "waiting"
        rig.echo.on_stream_open("m17-tst", "N0CALL")
        await rig.time.advance(5)
        assert rig.sends == [] and rig.phases() == [("waiting", None), ("dropped", "new_stream")]
        assert rig.echo.status()["state"] == "idle"

    run(body())


def test_turning_echo_off_drops_the_pending_echo() -> None:
    async def body() -> None:
        rig = Rig()
        rig.echo.update({"enabled": True})
        rig.echo.on_stream_close("m17-tst", stream())
        assert rig.echo.update({"enabled": False})["enabled"] is False
        await rig.time.advance(5)
        assert rig.sends == [] and rig.phases()[-1] == ("dropped", "off")

    run(body())


def test_a_refused_send_gives_refused_with_the_code() -> None:
    async def body() -> None:
        rig = Rig(refuse="disarmed")
        rig.echo.update({"enabled": True})
        rig.echo.on_stream_close("m17-tst", stream())
        await rig.time.advance(2)
        assert rig.phases() == [("waiting", None), ("refused", "disarmed")]

        later = Rig()
        later.echo.update({"enabled": True})
        later.echo.on_stream_close("m17-tst", stream())
        await later.time.advance(2)
        later.echo.on_send_finished({"send": "snd-1", "outcome": "refused", "refusal": "module_busy", "error": "x"})
        assert later.phases()[-1] == ("refused", "module_busy")

    run(body())


def test_sources_default_to_the_operator_and_can_be_named() -> None:
    async def body() -> None:
        rig = Rig()
        rig.echo.update({"enabled": True, "sources": ["ab1cd"]})
        assert rig.settings["sources"] == ["AB1CD"]
        rig.echo.on_stream_close("m17-tst", stream("N0CALL"))
        rig.echo.on_stream_close("m17-tst", stream("AB1CD"))
        assert rig.phases() == [("skipped", "not_allowed"), ("waiting", None)]

    run(body())


@pytest.mark.parametrize(
    "changes",
    [
        {"sources": ["*"]},
        {"sources": "N0CALL"},
        {"delay_s": 0.4},
        {"delay_s": 61},
        {"max_s": 31},
        {"max_s": 0},
        {"meta": "raw"},
        {"target": "Bad Id"},
        {"enabled": "yes"},
        {"colour": "red"},
    ],
)
def test_bad_changes_are_refused_and_change_nothing(changes: dict) -> None:
    rig = Rig()
    before = dict(rig.settings)
    with pytest.raises(ValueError):
        rig.echo.update(changes)
    assert rig.settings == before and rig.echo.enabled is False


def test_star_names_the_listener() -> None:
    with pytest.raises(ConfigError, match="reflector listener"):
        Rig().echo.update({"sources": ["*"]})


def test_enabled_is_never_saved(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    assert load_config(path).echo == default_echo()
    path.write_text(json.dumps({"echo": {"enabled": True, "delay_s": 3, "sources": ["n0call"]}}))
    config = load_config(path)
    assert "enabled" not in config.echo and config.echo["sources"] == ["N0CALL"]
    rig = Rig()
    echo = Echo(
        config.echo,
        operator=lambda: "N0CALL",
        is_ours=lambda s: False,
        start_send=rig.start_send,
        publish=rig.publish,
    )
    assert echo.update({"enabled": True, "max_s": 10})["enabled"] is True
    save_config(config, path)
    saved = json.loads(path.read_text())["echo"]
    assert "enabled" not in saved and saved["max_s"] == 10 and saved["delay_s"] == 3


@pytest.mark.parametrize(
    "text",
    [
        '{"echo": []}',
        '{"echo": {"sources": ["*"]}}',
        '{"echo": {"delay_s": 0.1}}',
        '{"tx": {"max_stream_s": 10}, "echo": {"max_s": 20}}',
        '{"echo": {"meta": "both"}}',
    ],
)
def test_bad_echo_config_raises(tmp_path: Path, text: str) -> None:
    path = tmp_path / "config.json"
    path.write_text(text)
    with pytest.raises(ConfigError):
        load_config(path)
