"""Clips over HTTP: list, upload (raw body), from a recording, and the decoded preview. Nothing here transmits."""

from __future__ import annotations

import asyncio
import io
import wave
from pathlib import Path

import httpx
import pytest
from server._server_helpers import write_config
from streams._streams_helpers import clean, make_stream

from m17bench.codec.base import PCM_FRAME_BYTES
from m17bench.config import load_config
from m17bench.daemon import Daemon
from m17bench.secret import TokenSource
from m17bench.server.app import create_app
from m17bench.store import ClipStore
from m17bench.store import clips as clips_mod


class FakeDecoder:
    name = "fake"
    version = "0.0"

    def decode_frames(self, frames: list[bytes | None]) -> bytes:
        return bytes(PCM_FRAME_BYTES * len(frames))


def _app(tmp_path: Path, decoders: list) -> tuple[Daemon, httpx.AsyncClient]:
    data = tmp_path / "data"
    config = write_config(tmp_path / "config.json", data, "127.0.0.1", 9)
    daemon = Daemon(load_config(config), config_path=None, data_dir=data, decoders=decoders)
    data.mkdir(mode=0o700, parents=True, exist_ok=True)
    tokens = TokenSource(data)
    app = create_app(daemon, manage=False, tokens=tokens)
    client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://127.0.0.1",
        headers={"Authorization": f"Bearer {tokens.current()}"},
        timeout=10,
    )
    return daemon, client


def run(coro) -> None:
    asyncio.run(coro)


def test_upload_a_c2_and_list_it(tmp_path: Path) -> None:
    async def body() -> None:
        daemon, c = _app(tmp_path, [])
        async with c:
            listed = (await c.get("/api/clips")).json()["clips"]
            assert [x["name"] for x in listed[:4]] == ["test_transmission", "ten_second_countdown", "tone", "sweep"]
            data = bytes(range(8)) * 30  # 30 frames
            r = await c.post("/api/clips", params={"name": "my take.c2"}, content=data)
            assert r.status_code == 201, r.text
            card = r.json()
            assert card["name"] == "my take" and card["kind"] == "c2" and card["frames"] == 15
            listed = (await c.get("/api/clips")).json()["clips"]
            assert card["id"] in [x["id"] for x in listed]
            assert not [p for p in daemon.data_dir.iterdir() if p.name.startswith(".upload-")]
            r = await c.post("/api/clips", params={"name": "notes.txt"}, content=data)
            assert r.status_code == 400 and ".c2" in r.json()["error"]
            r = await c.post("/api/clips", params={"name": "odd.c2"}, content=b"123")
            assert r.status_code == 400 and "8-byte" in r.json()["error"]

    run(body())


def test_an_upload_over_the_limit_is_refused_and_not_stored(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(clips_mod, "MAX_UPLOAD", 64)
    monkeypatch.setattr("m17bench.server.app.MAX_UPLOAD", 64)

    async def body() -> None:
        daemon, c = _app(tmp_path, [])
        async with c:
            r = await c.post("/api/clips", params={"name": "big.c2"}, content=bytes(72))
            assert r.status_code == 413 and "limit" in r.json()["error"]

            async def chunks():  # no Content-Length: the limit holds while reading
                for _ in range(9):
                    yield bytes(8)

            r = await c.post("/api/clips", params={"name": "big.c2"}, content=chunks())
            assert r.status_code == 413
            assert len((await c.get("/api/clips")).json()["clips"]) == 4
            assert not (daemon.data_dir / "clips").exists() or not list((daemon.data_dir / "clips").iterdir())

    run(body())


def test_a_wav_with_no_encoder_is_refused(tmp_path: Path) -> None:
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(bytes(3200))

    async def body() -> None:
        _, c = _app(tmp_path, [FakeDecoder()])  # decodes, but cannot encode
        async with c:
            r = await c.post("/api/clips", params={"name": "voice.wav"}, content=out.getvalue())
            assert r.status_code == 400 and "no encoder" in r.json()["error"]

    run(body())


def test_a_clip_from_a_recording(tmp_path: Path) -> None:
    async def body() -> None:
        daemon, c = _app(tmp_path, [])
        rec = daemon.store.write(make_stream(clean(20)), link="m17-tst", module="T")
        async with c:
            r = await c.post("/api/clips/from-recording", json={"recording": rec.id, "gaps": "silence"})
            assert r.status_code == 201, r.text
            card = r.json()
            assert card["kind"] == "recording" and card["source"] == f"rec:{rec.id}" and card["gaps"] == "silence"
            r = await c.post("/api/clips/from-recording", json={"recording": "20260101T000000Z-none"})
            assert r.status_code == 404
            r = await c.post("/api/clips/from-recording", json={"recording": rec.id, "gaps": "fill"})
            assert r.status_code == 400

    run(body())


def test_preview_decodes_with_the_first_decoder(tmp_path: Path) -> None:
    async def body() -> None:
        _, c = _app(tmp_path, [FakeDecoder()])
        async with c:
            r = await c.get("/api/clips/builtin:tone/preview.wav")
            assert r.status_code == 200 and r.headers["content-type"] == "audio/wav"
            with wave.open(io.BytesIO(r.content)) as w:
                frames = len(ClipStore(tmp_path / "scratch").builtin("tone").payloads)
                assert w.getframerate() == 8000 and w.getnframes() == frames * 2 * 160
            assert (await c.get("/api/clips/builtin:nope/preview.wav")).status_code == 404
            assert (await c.get("/api/clips/deadbeefdead/preview.wav")).status_code == 404
            r = await c.get("/api/clips/builtin:tone/preview.wav", params={"decoder": "other"})
            assert r.status_code == 409 and "not found" in r.json()["error"]

    run(body())


def test_preview_with_no_decoder_is_409(tmp_path: Path) -> None:
    async def body() -> None:
        _, c = _app(tmp_path, [])
        async with c:
            r = await c.get("/api/clips/builtin:tone/preview.wav")
            assert r.status_code == 409 and r.json()["error"].startswith("no decoder found")

    run(body())
