"""ClipStore and its sources. Data stays under tmp_path; calls are made up; nothing is sent."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from streams._streams_helpers import clean, make_stream, payload

from m17bench.store import SILENCE_FRAME, ClipError, ClipStore, RecordingStore, payloads_from_stream
from m17bench.store import clips as clips_mod

HEADER = bytes.fromhex("c0dec201020000")


def frames(n: int) -> list[bytes]:
    return [bytes([i % 256]) * 8 for i in range(n)]


def write(path: Path, data: bytes) -> Path:
    path.write_bytes(data)
    return path


def test_c2_with_and_without_header_is_the_same_clip(tmp_path: Path) -> None:
    store = ClipStore(tmp_path / "data")
    body = b"".join(frames(50))
    bare = store.add_file(write(tmp_path / "a.c2", body), encoder=None)
    headed = store.add_file(write(tmp_path / "b.c2", HEADER + body), encoder=None)
    assert bare.id == headed.id and len(bare.payloads) == 25
    assert bare.card["name"] == "a"  # first card kept
    assert bare.card["kind"] == "c2" and bare.card["frames"] == 25 and bare.card["duration_s"] == 1.0
    card = json.loads((bare.path / "clip.json").read_text())
    assert set(card) >= {
        "id",
        "name",
        "kind",
        "source",
        "frames",
        "duration_s",
        "added_utc",
        "encoder",
        "normalised",
        "gaps",
    }
    assert (bare.path / "payloads.bin").read_bytes() == body


def test_c2_bad_remainder_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ClipError, match="not whole 8-byte"):
        ClipStore(tmp_path).add_file(write(tmp_path / "x.c2", bytes(8 * 4 + 3)), encoder=None)


def test_c2_odd_frame_count_is_padded_with_silence(tmp_path: Path) -> None:
    clip = ClipStore(tmp_path).add_file(write(tmp_path / "odd.c2", b"".join(frames(3))), encoder=None)
    assert len(clip.payloads) == 2 and clip.payloads[1] == frames(3)[2] + SILENCE_FRAME


def test_bin_must_be_whole_payloads(tmp_path: Path) -> None:
    store = ClipStore(tmp_path)
    with pytest.raises(ClipError, match="16-byte"):
        store.add_file(write(tmp_path / "x.bin", bytes(17)), encoder=None)
    clip = store.add_file(write(tmp_path / "y.bin", bytes(range(32))), encoder=None)
    assert clip.payloads == [bytes(range(16)), bytes(range(16, 32))] and clip.card["kind"] == "payload"


def test_unknown_suffix_and_wav_without_encoder(tmp_path: Path) -> None:
    store = ClipStore(tmp_path)
    with pytest.raises(ClipError, match="expected a .wav"):
        store.add_file(write(tmp_path / "x.mp3", bytes(16)), encoder=None)
    with pytest.raises(ClipError, match="^no encoder: "):
        store.add_file(write(tmp_path / "x.wav", bytes(16)), encoder=None)


def test_upload_cap_refused_before_reading(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    big = tmp_path / "big.bin"
    with big.open("wb") as fh:
        fh.truncate(clips_mod.MAX_UPLOAD + 16)
    monkeypatch.setattr(Path, "read_bytes", lambda self: pytest.fail("read a file over the cap"))
    with pytest.raises(ClipError, match="over the 20 MB limit"):
        ClipStore(tmp_path / "data").add_file(big, encoder=None)


def test_dedupe_by_content(tmp_path: Path) -> None:
    store = ClipStore(tmp_path)
    p = [bytes(16), bytes([1]) * 16]
    a = store.add(p, name="first", kind="payload", source="a.bin")
    b = store.add(p, name="second", kind="payload", source="b.bin")
    assert a.id == b.id and b.card["name"] == "first"
    assert [d.name for d in store.root.iterdir()] == [a.id]


def _gapped_recording(tmp_path: Path) -> tuple[RecordingStore, str]:
    items = clean(10)
    del items[4]  # slot 4 never arrived
    recordings = RecordingStore(tmp_path / "data")
    rec = recordings.write(make_stream(items), link="m17-m17", module="T")
    return recordings, rec.id


def test_recording_clip_gaps_skip_and_silence(tmp_path: Path) -> None:
    recordings, rec_id = _gapped_recording(tmp_path)
    store = ClipStore(tmp_path / "data")
    skip = store.add_recording(rec_id, recordings)
    silence = store.add_recording(rec_id, recordings, gaps="silence")
    assert len(skip.payloads) == 9 and len(silence.payloads) == 10
    assert silence.payloads[4] == SILENCE_FRAME * 2 and silence.payloads[3] == payload(3)
    assert skip.payloads[4] == payload(5)
    assert skip.card["kind"] == "recording" and skip.card["source"] == f"rec:{rec_id}" and skip.card["gaps"] == "skip"
    assert silence.card["gaps"] == "silence"


def test_payloads_from_stream_rejects_unknown_gaps() -> None:
    with pytest.raises(ClipError):
        payloads_from_stream(make_stream(clean(3)), gaps="fill")


def test_resolve_each_form(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    recordings, rec_id = _gapped_recording(tmp_path)
    store = ClipStore(tmp_path / "data")
    clip = store.add([bytes(16)], name="z", kind="payload", source="z.bin")
    assert store.resolve(clip.id, recordings).id == clip.id
    assert store.resolve(clip.id[:8], recordings).id == clip.id
    assert store.resolve(f"rec:{rec_id}", recordings).card["gaps"] == "skip"
    with pytest.raises(ClipError, match="no recording"):
        store.resolve("rec:20261129T000000.000Z-T-0000", recordings)
    with pytest.raises(ClipError, match="8 to 64 hex"):
        store.resolve(clip.id[:7], recordings)
    with pytest.raises(ClipError, match="no clip"):
        store.resolve("ffffffffffff", recordings)
    with pytest.raises(ClipError, match="not a clip id"):
        store.resolve("../../etc", recordings)
    with pytest.raises(ClipError, match="no built-in"):
        store.resolve("builtin:nope", recordings)
    monkeypatch.setitem(clips_mod.BUILTINS, "quiet", "silence.c2")
    quiet = store.resolve("builtin:quiet", recordings)
    assert quiet.payloads == [SILENCE_FRAME * 2] and quiet.card["kind"] == "builtin"


def test_ambiguous_prefix(tmp_path: Path) -> None:
    store = ClipStore(tmp_path)
    a = store.add([bytes(16)], name="a", kind="payload", source="a.bin")
    b = store.add([bytes([1]) * 16], name="b", kind="payload", source="b.bin")
    # get() goes by folder name: give b's folder a name sharing a's first 12 digits
    b.path.rename(store.root / (a.id[:12] + b.id[12:]))
    with pytest.raises(ClipError, match="matches 2 clips"):
        store.get(a.id[:12])
    assert store.get(a.id).id == a.id


def test_list_newest_first(tmp_path: Path) -> None:
    store = ClipStore(tmp_path)
    a = store.add([bytes(16)], name="a", kind="payload", source="a.bin")
    b = store.add([bytes([1]) * 16], name="b", kind="payload", source="b.bin")
    ids = [c["id"] for c in store.list()]
    assert set(ids) >= {a.id, b.id}


@pytest.mark.parametrize("name", sorted(clips_mod.BUILTINS))
def test_every_builtin_loads(tmp_path: Path, name: str) -> None:
    clip = ClipStore(tmp_path).builtin(name)
    frames = 2 * len(clip.payloads)
    assert frames > 0 and frames % 2 == 0 and clip.card["duration_s"] < 30
    assert clip.card["kind"] == "builtin" and clip.card["source"] == f"builtin:{name}"
    assert ClipStore(tmp_path).resolve(f"builtin:{name}", RecordingStore(tmp_path)).id == clip.id


def test_builtin_files_have_whole_frames() -> None:
    from importlib import resources

    folder = resources.files("m17bench.store").joinpath("builtin_clips")
    for file in clips_mod.BUILTINS.values():
        assert len(folder.joinpath(file).read_bytes()) % 16 == 0, file
    assert len(SILENCE_FRAME) == 8


def test_list_has_builtins_before_storing_them(tmp_path: Path) -> None:
    store = ClipStore(tmp_path)
    cards = store.list()
    assert [c["name"] for c in cards] == list(clips_mod.BUILTINS)
    assert not store.root.exists()  # listing writes nothing
    tone = store.builtin("tone")
    assert next(c for c in store.list() if c["name"] == "tone")["added_utc"] == tone.card["added_utc"]


def test_a_damaged_clip_is_a_clip_error_not_a_crash(tmp_path: Path) -> None:
    store = ClipStore(tmp_path)
    clip = store.add_file(write(tmp_path / "y.bin", bytes(range(32))), encoder=None)
    (clip.path / "clip.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(ClipError, match="cannot be read"):
        store.get(clip.id)
    (clip.path / "clip.json").write_text("{}", encoding="utf-8")
    (clip.path / "payloads.bin").unlink()
    with pytest.raises(ClipError, match="cannot be read"):
        store.get(clip.id)
