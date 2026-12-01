"""The daemon without HTTP: the event hub, a link runtime against the loopback fake reflector, saved link changes."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from server._server_helpers import datagrams, wait_until, write_config

from m17bench.config import load_config
from m17bench.daemon import QUEUE_SIZE, Daemon, DaemonError, EventHub


@pytest.fixture(autouse=True)
def no_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    monkeypatch.delenv("M17BENCH_C2FX_CLI", raising=False)


def test_hub_filters_types_and_drops_the_oldest_when_full() -> None:
    async def body() -> None:
        hub = EventHub()
        every = hub.subscribe()
        only = hub.subscribe({"stream_open"})
        for n in range(QUEUE_SIZE + 10):
            hub.publish({"type": "stream_progress", "n": n})
        hub.publish({"type": "stream_open"})
        first = await every.get(0)
        assert first["n"] == 11 and first["utc"].endswith("Z")  # 11 dropped, oldest first
        assert (await only.get(0))["type"] == "stream_open"
        assert await only.get(0.01) is None
        hub.close()
        with pytest.raises(StopAsyncIteration):
            await only.get(0)

    asyncio.run(body())


async def _run_daemon(fake, tmp_path: Path, *, capture: bool, send) -> tuple[Daemon, list[dict]]:
    host, port = await fake.start()
    config_path = write_config(tmp_path / "config.json", tmp_path / "data", host, port, capture=capture)
    daemon = Daemon(load_config(config_path), config_path=config_path, decoders=[])
    sub = daemon.events.subscribe()
    await daemon.start()
    await wait_until(lambda: fake.clients)
    await send(fake)
    events: list[dict] = []
    while not any(e["type"] == "stream_close" for e in events):
        events.append(await asyncio.wait_for(sub.get(), 5))
    await daemon.stop()
    await fake.stop()
    return daemon, events


def test_a_stream_is_recorded_and_announced(fake_reflector, tmp_path: Path) -> None:
    async def send(f):
        await f.send_to_clients("T", datagrams(0xAC2B), gap_s=0.01)

    daemon, events = asyncio.run(_run_daemon(fake_reflector(), tmp_path, capture=True, send=send))
    types = [e["type"] for e in events]
    assert types.index("stream_open") < types.index("stream_close")
    assert "link_status" in types and 1 <= types.count("stream_progress") <= 4
    close = events[-1]
    assert close["recorded"] is True and close["whole"] is True and close["frames"] == 78
    assert close["src"] == "N0CALL" and close["dst"] == "BROADCAST"
    [card] = daemon.store.list()
    assert card["id"] == close["id"] and card["link"] == "m17-tst" and card["self"] is True
    counts = close["counts"]
    late_frames = counts.pop("late_frames")  # arrival timing: a busy machine can make loopback frames late
    assert counts == {"missing": 0, "repeats": 0, "conflicts": 0, "crc_fail": 0, "late": 0}
    assert late_frames >= 0 and close["duration_s"] > 0
    # Each progress carries the classes of the packets since the last one, in arrival order, none twice.
    classes = [c for e in events if e["type"] == "stream_progress" for c in e["classes"]]
    frames = [c for c in classes if c != [0, "trailer"]]  # a busy machine may report the trailer too
    assert frames and [fn for fn, _ in frames] == list(range(len(frames)))
    assert {cls for _, cls in frames} == {"ok"} and classes[: len(frames)] == frames


def test_progress_marks_the_frames_a_gap_skipped(fake_reflector, tmp_path: Path) -> None:
    async def send(f):
        packets = datagrams(0x5151)
        await f.send_to_clients("T", packets[:10] + packets[13:], gap_s=0.01)  # frames 10-12 never arrive

    _, events = asyncio.run(_run_daemon(fake_reflector(), tmp_path, capture=True, send=send))
    classes = [c for e in events if e["type"] == "stream_progress" for c in e["classes"]]
    assert [fn for fn, cls in classes if cls == "missing"] == [10, 11, 12]
    assert [13, "gap"] in classes
    assert events[-1]["counts"]["missing"] == 3 and events[-1]["whole"] is False


def test_capture_off_announces_without_writing(fake_reflector, tmp_path: Path) -> None:
    async def send(f):
        await f.send_to_clients("T", datagrams(0x1234))

    daemon, events = asyncio.run(_run_daemon(fake_reflector(), tmp_path, capture=False, send=send))
    close = events[-1]
    assert close["recorded"] is False and "id" not in close and close["frames"] == 78 and close["whole"] is True
    assert daemon.store.list() == []


def test_link_changes_are_saved(tmp_path: Path) -> None:
    async def body() -> None:
        config_path = tmp_path / "config.json"
        config_path.write_text(json.dumps({"data_dir": str(tmp_path / "data"), "future": 1}))
        daemon = Daemon(load_config(config_path), config_path=config_path, decoders=[])
        await daemon.start()
        added = await daemon.add_link({"id": "a", "host": "127.0.0.1", "port": 9, "module": "c", "enabled": False})
        assert added["module"] == "C" and added["running"] is False and added["state"] == "stopped"
        with pytest.raises(DaemonError) as dup:
            await daemon.add_link({"id": "a", "host": "127.0.0.1", "module": "C"})
        assert dup.value.status == 409
        await daemon.update_link("a", {"capture": False})
        saved = json.loads(config_path.read_text())
        assert saved["future"] == 1 and saved["links"][0]["capture"] is False
        assert config_path.stat().st_mode & 0o777 == 0o600
        with pytest.raises(DaemonError) as nope:
            await daemon.update_link("a", {"host": "elsewhere"})
        assert nope.value.status == 400
        with pytest.raises(DaemonError) as no_call:
            await daemon.link_up("a")  # no operator callsign
        assert no_call.value.status == 409
        await daemon.remove_link("a")
        assert json.loads(config_path.read_text())["links"] == []
        with pytest.raises(DaemonError) as missing:
            await daemon.remove_link("a")
        assert missing.value.status == 404
        await daemon.stop()

    asyncio.run(body())


def test_the_daemon_prunes_at_start_and_announces_it(fake_reflector, tmp_path: Path) -> None:
    from streams._streams_helpers import clean, make_stream

    from m17bench.store import RecordingStore

    async def body() -> None:
        fake = fake_reflector()
        host, port = await fake.start()
        data = tmp_path / "data"
        store = RecordingStore(data)
        old = store.write(make_stream(clean(78)), link="m17-tst", module="T").id  # 2026-11-29: days ago by now
        kept = store.write(make_stream(clean(78)), link="m17-tst", module="T").id
        store.label(kept, label="keep")
        config_path = write_config(tmp_path / "config.json", data, host, port)
        raw = json.loads(config_path.read_text())
        raw["capture"] = {"retention_days": 0}
        config_path.write_text(json.dumps(raw))
        daemon = Daemon(load_config(config_path), config_path=config_path, decoders=[])
        sub = daemon.events.subscribe({"recording_deleted"})
        await daemon.start()
        try:
            event = await sub.get(5)
            assert event is not None and event["type"] == "recording_deleted" and event["id"] == old
            assert [c["id"] for c in daemon.store.list()] == [kept]
        finally:
            await daemon.stop()
            await fake.stop()

    asyncio.run(body())


async def _link_against(fake, tmp_path: Path, **link) -> tuple[dict, int]:
    """Run the daemon's one link for a second against ``fake``; return its status and the CONNs the fake saw."""
    host, port = await fake.start()
    config_path = write_config(tmp_path / "config.json", tmp_path / "data", host, port, **link)
    daemon = Daemon(load_config(config_path), config_path=config_path, decoders=[])
    await daemon.start()
    await asyncio.sleep(1.0)
    [status] = daemon.links()
    conns = fake.count(b"CONN")
    await daemon.stop()
    await fake.stop()
    return status, conns


def test_lstn_fallback_off_stays_listen_only(fake_reflector, tmp_path: Path) -> None:
    status, conns = asyncio.run(_link_against(fake_reflector(accept_lstn=False), tmp_path, lstn_fallback=False))
    assert status["lstn_fallback"] is False and status["state"] == "refused" and conns == 0
    assert "listen-only" in status["status"]["refused_reason"]


def test_lstn_fallback_on_by_default_links_with_conn(fake_reflector, tmp_path: Path) -> None:
    status, conns = asyncio.run(_link_against(fake_reflector(accept_lstn=False), tmp_path))
    assert status["lstn_fallback"] is True and status["status"]["mode"] == "conn-fallback" and conns >= 1


def test_start_send_counts_the_send_as_ours_from_acceptance(fake_reflector, tmp_path: Path) -> None:
    """``Daemon.start_send`` calls ``Sender.remember`` with the clip's payloads before the send runs."""

    async def body() -> None:
        fake = fake_reflector()
        host, port = await fake.start()
        config_path = write_config(tmp_path / "config.json", tmp_path / "data", host, port, capture=False)
        daemon = Daemon(load_config(config_path), config_path=config_path, decoders=[])
        remembered: list[list[bytes]] = []
        daemon.sender.remember = remembered.append  # type: ignore[method-assign]

        async def not_run(*_args, **_kwargs) -> None:  # accepted, but nothing goes to the socket
            return None

        daemon._run_send = not_run  # type: ignore[method-assign]
        await daemon.start()
        try:
            await wait_until(lambda: fake.clients)
            await daemon.arm(5)
            payloads = [bytes([n]) * 16 for n in range(3)]
            info = await daemon.start_send(clip=payloads)
            assert info["frames"] == 3
            assert remembered == [payloads]
        finally:
            await daemon.stop()
            await fake.stop()

    asyncio.run(body())


def test_link_status_says_whether_the_reflector_is_off_the_lan(fake_reflector, tmp_path: Path, monkeypatch) -> None:
    async def body() -> None:
        fake = fake_reflector()
        host, port = await fake.start()
        config_path = write_config(tmp_path / "config.json", tmp_path / "data", host, port)
        daemon = Daemon(load_config(config_path), config_path=config_path, decoders=[])
        await daemon.start()
        try:
            await wait_until(lambda: fake.clients)
            [link] = daemon.links()
            assert link["status"]["off_lan"] is False  # the fake is on 127.0.0.1
            monkeypatch.setattr("m17bench.daemon.is_lan_or_loopback", lambda address: False)
            [link] = daemon.links()
            assert link["status"]["off_lan"] is True
        finally:
            await daemon.stop()
            await fake.stop()

    asyncio.run(body())


def test_arming_with_public_ok_announces_the_saved_hosts(fake_reflector, tmp_path: Path) -> None:
    async def body() -> None:
        fake = fake_reflector()
        host, port = await fake.start()
        config_path = write_config(tmp_path / "config.json", tmp_path / "data", host, port)
        raw = json.loads(config_path.read_text())
        raw["operator_callsign"] = "N0CALL"
        config_path.write_text(json.dumps(raw))
        daemon = Daemon(load_config(config_path), config_path=config_path, decoders=[])
        sub = daemon.events.subscribe({"tx_state"})
        await daemon.start()
        try:
            await daemon.arm(1, ["reflector.example.test"])
            states = []
            while (event := await sub.get(0.2)) is not None:
                states.append(event)
            assert states[-1]["armed"] is True and states[-1]["public_ok"] == ["reflector.example.test"]
        finally:
            await daemon.stop()
            await fake.stop()

    asyncio.run(body())
