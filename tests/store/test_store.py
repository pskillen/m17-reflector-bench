"""RecordingStore, load_stream, inside() and the .m17s importer. Data stays under tmp_path; calls are made up."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest
from streams._streams_helpers import clean, make_stream, packet

from m17bench.store import PathError, RecordingStore, import_m17s, inside, load_stream

UTC_NAME = "20261129T154532.086793Z"


def write_clean(store: RecordingStore, **kw):
    kw.setdefault("link", "m17-m17")
    kw.setdefault("module", "T")
    return store.write(make_stream(clean(78)), **kw)


def test_write_list_get_label_remove(tmp_path: Path) -> None:
    store = RecordingStore(tmp_path)
    rec = write_clean(store)
    assert rec.id == "20261129T154532.086Z-T-ac2b"
    assert rec.path == tmp_path / "recordings" / "2026" / "11" / rec.id
    assert sorted(p.name for p in rec.path.iterdir()) == [
        "packets.ndjson",
        "payload.c2",
        "recording.json",
        "report.json",
    ]
    assert (rec.path / "payload.c2").stat().st_size == 78 * 2 * 8

    report = json.loads((rec.path / "report.json").read_text())
    assert report["id"] == rec.id and report["schema"] == 1 and report["link"] == "m17-m17"
    assert report["files"] == {"packets": "packets.ndjson", "c2": "payload.c2", "wav": {}}
    assert report["decoders"] == {}
    assert report["frames"]["last_fn"] == 77 and report["verdict"]["whole"] is True

    card = rec.card
    assert set(card) == {"id", "link", "module", "src", "dst", "started_utc", "duration_s", "frames", "whole", "self",
                         "sent_by", "label", "notes", "tags", "imported_from", "timing"}  # fmt: skip
    assert card["src"] == "N0CALL" and card["dst"] == "BROADCAST" and card["frames"] == 78 and card["whole"] is True
    assert card["timing"] == "measured" and card["self"] is False and card["imported_from"] is None
    assert card["sent_by"] is None and report["sent_by"] is None

    assert [c["id"] for c in store.list()] == [rec.id]
    assert store.get(rec.id).report == report

    card = store.label(rec.id, label="first", notes="clean over", tags=["bench", "t"])
    assert (card["label"], card["notes"], card["tags"]) == ("first", "clean over", ["bench", "t"])
    assert store.get(rec.id).card["label"] == "first"
    assert store.label(rec.id, notes="only notes")["label"] == "first"

    store.remove(rec.id)
    assert store.list() == []
    with pytest.raises(KeyError):
        store.get(rec.id)


def test_list_filters_and_order(tmp_path: Path) -> None:
    store = RecordingStore(tmp_path)
    early = write_clean(store)
    later_items = [(p, t + 60_000) for p, t in clean(78)]
    later = store.write(make_stream(later_items), link="l", module="T")
    gapped = [item for item in clean(78) if item[0].frame_number != 12]
    gapped_rec = store.write(make_stream([(p, t + 120_000) for p, t in gapped]), link="l", module="T")
    assert [c["id"] for c in store.list()] == [gapped_rec.id, later.id, early.id]
    assert [c["id"] for c in store.list(issues=True)] == [gapped_rec.id]
    assert len(store.list(issues=False)) == 2
    assert [c["id"] for c in store.list(since="2026-11-29T15:46:00")] == [gapped_rec.id, later.id]
    assert store.list(src="ab1cd") == [] and len(store.list(src="n0call")) == 3


def test_list_filters_by_link_ours_and_label(tmp_path: Path) -> None:
    store = RecordingStore(tmp_path)
    heard = write_clean(store, link="m17-one")
    sent = store.write(make_stream([(p, t + 60_000) for p, t in clean(78)]), link="m17-two", module="T", sent_by="s1")
    tagged = store.write(make_stream([(p, t + 120_000) for p, t in clean(78)]), link="m17-two", module="T")
    store.label(heard.id, label="Bench Test")
    store.label(tagged.id, tags=["quiet", "bench-two"])
    assert [c["id"] for c in store.list(link="m17-one")] == [heard.id]
    assert [c["id"] for c in store.list(link="m17-two")] == [tagged.id, sent.id]
    assert [c["id"] for c in store.list(ours=True)] == [sent.id]
    assert [c["id"] for c in store.list(ours=False)] == [tagged.id, heard.id]
    assert [c["id"] for c in store.list(label="bench test")] == [heard.id]
    assert [c["id"] for c in store.list(label="BENCH")] == [tagged.id, heard.id]
    assert store.list(label="nothing") == []
    assert [c["id"] for c in store.list(link="m17-two", ours=False)] == [tagged.id]


def test_id_collision_gets_suffix(tmp_path: Path) -> None:
    store = RecordingStore(tmp_path)
    a, b, c = (write_clean(store) for _ in range(3))
    assert b.id == a.id + "-2" and c.id == a.id + "-3"
    assert store.get(b.id).report["id"] == b.id


def test_no_module_uses_x(tmp_path: Path) -> None:
    assert write_clean(RecordingStore(tmp_path), module=None).id.endswith("-X-ac2b")


def test_packets_read_only_and_round_trip(tmp_path: Path) -> None:
    store = RecordingStore(tmp_path)
    original = make_stream(clean(78))
    rec = store.write(original, link="m17-m17", module="T")
    mode = stat.S_IMODE((rec.path / "packets.ndjson").stat().st_mode)
    assert mode == 0o444
    first = json.loads((rec.path / "packets.ndjson").read_text().splitlines()[0])
    assert first["peer"] == "192.0.2.1:17000" and first["len"] == 54 and first["hex"].startswith("4d313720")

    loaded = load_stream(rec.path)
    assert loaded.link == "m17-m17" and loaded.peer == original.peer and loaded.sid == original.sid
    assert loaded.ended_by == "end_bit"
    assert [r.arrival for r in loaded.packets] == [r.arrival for r in original.packets]
    assert [r.packet for r in loaded.packets] == [r.packet for r in original.packets]


def test_partial_dirs_are_never_listed(tmp_path: Path) -> None:
    store = RecordingStore(tmp_path)
    rec = write_clean(store)
    half = rec.path.with_name("20261129T160000.000Z-T-beef.partial")
    half.mkdir()
    (half / "recording.json").write_text(json.dumps({"id": "x", "started_utc": "2099"}))
    assert [c["id"] for c in store.list()] == [rec.id]
    with pytest.raises(KeyError):
        store.get("20261129T160000.000Z-T-beef")


def test_get_refuses_path_tricks(tmp_path: Path) -> None:
    store = RecordingStore(tmp_path)
    for bad in ("../etc", "2026/11/x", ""):
        with pytest.raises(KeyError):
            store.get(bad)


def test_inside_refuses_dotdot_and_symlinks(tmp_path: Path) -> None:
    root = tmp_path / "root"
    (root / "a").mkdir(parents=True)
    assert inside(root, Path("a/b")) == root.resolve() / "a" / "b"
    with pytest.raises(PathError):
        inside(root, Path("../outside"))
    with pytest.raises(PathError):
        inside(root, Path("a/../../outside"))
    os.symlink(tmp_path, root / "link")
    with pytest.raises(PathError):
        inside(root, Path("link/x"))


def write_m17s(directory: Path, lines: list[str], *, name: str = f"{UTC_NAME}-ac2b", summary: dict | None = None):
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{name}.m17s"
    path.write_text("\n".join(lines) + "\n")
    if summary is not None:
        path.with_suffix(".json").write_text(json.dumps(summary))
    return path


def clean_lines() -> list[str]:
    return [p.to_bytes().hex() for p, _ in clean(78)]


def test_import_m17s(tmp_path: Path) -> None:
    store = RecordingStore(tmp_path / "data")
    path = write_m17s(tmp_path / "in", clean_lines(), summary={"src": "N0CALL", "self": True, "frames": 78})
    [rec] = import_m17s(path, store, module="T")
    assert rec.id == "20261129T154532.086Z-T-ac2b"
    assert rec.report["frames"]["last_fn"] == 77 and rec.report["frames"]["trailer"] == 1
    assert rec.report["verdict"]["whole"] is True and rec.report["timing"] is None
    assert rec.report["started_utc"] == "2026-11-29T15:45:32.086793Z"
    assert rec.report["duration_s"] == 3.12
    assert rec.report["import"] == {"file": path.name, "bad_lines": 0}
    assert rec.card["timing"] == "synthetic" and rec.card["imported_from"] == path.name and rec.card["self"] is True
    assert rec.card["link"] == "import"
    times = [r.arrival.t_mono_ns for r in load_stream(rec.path).packets]
    assert times[1] - times[0] == 40_000_000


def test_import_counts_bad_lines(tmp_path: Path) -> None:
    lines = clean_lines()
    lines.insert(5, "not hex at all")
    lines.insert(9, "4d313720")  # hex, but not a stream packet
    lines.insert(12, "")
    [rec] = import_m17s(write_m17s(tmp_path / "in", lines), RecordingStore(tmp_path / "data"))
    assert rec.report["import"]["bad_lines"] == 2
    assert rec.report["packets"] == 79 and rec.report["verdict"]["whole"] is True
    assert rec.id.endswith("-X-ac2b")


def test_import_directory(tmp_path: Path) -> None:
    directory = tmp_path / "in"
    write_m17s(directory, clean_lines())
    other = [packet(i if i < 9 else i | 0x8000, sid=0x0B0B).to_bytes().hex() for i in range(10)]
    write_m17s(directory, other, name="20261129T155000.000000Z-0b0b")
    recs = import_m17s(directory, RecordingStore(tmp_path / "data"), module="T")
    assert [r.report["sid"] for r in recs] == ["ac2b", "0b0b"]
