"""``POST /api/compare``: two sides frame by frame, and the decoder check. Sides are ids, never paths."""

from __future__ import annotations

import asyncio
from array import array
from pathlib import Path

import httpx
from server._server_helpers import write_config
from streams._streams_helpers import clean, make_stream, packet, payload

from m17bench.codec.base import PCM_FRAME_BYTES
from m17bench.config import load_config
from m17bench.daemon import Daemon
from m17bench.secret import TokenSource
from m17bench.server.app import create_app
from m17bench.store import ClipStore


class Constant:
    version = "1.0"

    def __init__(self, name: str, level: int) -> None:
        self.name, self.level = name, level

    def decode_frames(self, frames: list[bytes | None]) -> bytes:
        return array("h", [self.level] * (PCM_FRAME_BYTES // 2) * len(frames)).tobytes()


def _app(tmp_path: Path, decoders: list) -> tuple[Daemon, httpx.AsyncClient]:
    data = tmp_path / "data"
    config = write_config(tmp_path / "config.json", data, "127.0.0.1", 9)
    daemon = Daemon(load_config(config), config_path=None, data_dir=data, decoders=decoders)
    data.mkdir(mode=0o700, parents=True, exist_ok=True)
    tokens = TokenSource(data)
    client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_app(daemon, manage=False, tokens=tokens)),
        base_url="http://127.0.0.1",
        headers={"Authorization": f"Bearer {tokens.current()}"},
        timeout=10,
    )
    return daemon, client


def _write(daemon: Daemon, items) -> str:
    return daemon.store.write(make_stream(items), link="m17-tst", module="T").id


def run(coro) -> None:
    asyncio.run(coro)


def test_a_dropped_frame_is_missing_in_b(tmp_path: Path) -> None:
    async def body() -> None:
        daemon, c = _app(tmp_path, [])
        async with c:
            full = clean(30, trailer=False)
            a = _write(daemon, full)
            b = _write(daemon, full[:5] + full[6:])
            r = await c.post("/api/compare", json={"a": a, "b": b})
            assert r.status_code == 200, r.text
            assert "decoders" not in r.json()
            frames = r.json()["frames"]
            assert frames["matched"] == 29 and frames["expected"] == 30 and frames["first_mismatch"] == 5
            assert frames["frames"][5] == {"slot": 5, "status": "missing_b"}
            hexed = (await c.post("/api/compare", json={"a": a, "b": b, "payloads": True})).json()["frames"]
            assert hexed["frames"][5]["b"] is None and len(hexed["frames"][5]["a"]) == 32
            assert hexed["frames"][4]["a"] == hexed["frames"][4]["b"]

    run(body())


def test_align_auto_finds_a_shift(tmp_path: Path) -> None:
    async def body() -> None:
        daemon, c = _app(tmp_path, [])
        async with c:
            a = _write(daemon, clean(20, trailer=False))
            # b carries a's voice three slots late: slot n holds what a had at slot n - 3
            b = _write(daemon, [(packet(i, data=payload(i - 3)), i * 40.0) for i in range(3, 20)])
            plain = (await c.post("/api/compare", json={"a": a, "b": b})).json()["frames"]
            assert plain["offset"] == 0 and plain["matched"] < 20
            shifted = (await c.post("/api/compare", json={"a": a, "b": b, "align": "auto"})).json()["frames"]
            assert (shifted["offset"], shifted["matched"]) == (3, 17), shifted["offset"]
            r = await c.post("/api/compare", json={"a": a, "b": b, "align": "sideways"})
            assert r.status_code == 400

    run(body())


def test_a_clip_against_a_recording(tmp_path: Path) -> None:
    async def body() -> None:
        daemon, c = _app(tmp_path, [])
        async with c:
            rec_id = _write(daemon, clean(20))
            clip = ClipStore(daemon.data_dir).add_recording(rec_id, daemon.store)
            r = await c.post("/api/compare", json={"a": f"rec:{rec_id}", "b": clip.id[:12]})
            assert r.status_code == 200, r.text
            frames = r.json()["frames"]
            assert frames["whole"] and frames["matched"] == 20
            builtin = await c.post("/api/compare", json={"a": "builtin:tone", "b": rec_id})
            assert builtin.status_code == 200 and not builtin.json()["frames"]["whole"]

    run(body())


def test_a_path_or_unknown_side_is_404(tmp_path: Path) -> None:
    async def body() -> None:
        daemon, c = _app(tmp_path, [])
        async with c:
            rec_id = _write(daemon, clean(10))
            folder = daemon.store.path_of(rec_id)
            for side in (str(folder), f"../{rec_id}", "/etc/passwd", "20260101T000000Z-none", "rec:nothing"):
                r = await c.post("/api/compare", json={"a": rec_id, "b": side})
                assert r.status_code == 404, side
                assert side not in r.json()["error"]
            r = await c.post("/api/compare", json={"a": rec_id})
            assert r.status_code == 400 and "decoders" in r.json()["error"]

    run(body())


def test_the_decoder_check_and_too_few_decoders(tmp_path: Path) -> None:
    async def body() -> None:
        daemon, c = _app(tmp_path, [Constant("one", 1000), Constant("two", 1010)])
        async with c:
            rec_id = _write(daemon, clean(10))
            r = await c.post("/api/compare", json={"a": rec_id, "decoders": True})
            assert r.status_code == 200, r.text
            assert "frames" not in r.json()
            [pair] = r.json()["decoders"]["pairs"]
            assert pair["a"] == "one" and pair["max_abs"] == 10 and pair["samples"] == 10 * 2 * 160
            both = (await c.post("/api/compare", json={"a": rec_id, "b": rec_id, "decoders": True})).json()
            assert both["frames"]["whole"] and both["decoders"]["pairs"]
        (tmp_path / "one").mkdir()
        _, c = _app(tmp_path / "one", [Constant("one", 1)])
        async with c:
            r = await c.post("/api/compare", json={"a": "builtin:tone", "decoders": True})
            assert r.status_code == 409 and "needs two decoders; found: one" in r.json()["error"]

    run(body())
