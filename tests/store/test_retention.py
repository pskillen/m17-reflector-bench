"""Retention: ``RecordingStore.prune`` by age and by size. Labelled and tagged recordings are always kept."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from streams._streams_helpers import clean, make_stream

from m17bench.store import RecordingStore

DAY_MS = 86_400_000.0
NOW = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)  # ten days after the helpers' 2026-11-29 start


def write_aged(store: RecordingStore, days_after_start: int) -> str:
    items = [(p, t + days_after_start * DAY_MS) for p, t in clean(78)]
    return store.write(make_stream(items), link="m17-m17", module="T").id


def three(tmp_path: Path) -> tuple[RecordingStore, list[str]]:
    store = RecordingStore(tmp_path)
    return store, [write_aged(store, d) for d in (0, 4, 8)]  # 10, 6 and 2 days old at NOW


def ids(store: RecordingStore) -> set[str]:
    return {c["id"] for c in store.list()}


def test_no_limits_keeps_everything(tmp_path: Path) -> None:
    store, made = three(tmp_path)
    assert store.prune(retention_days=None, max_gb=None, now=NOW) == []
    assert ids(store) == set(made)


def test_by_age_oldest_first_and_a_labelled_one_is_kept(tmp_path: Path) -> None:
    store, (old, middle, new) = three(tmp_path)
    store.label(old, label="keep me")
    assert store.prune(retention_days=5, max_gb=None, now=NOW) == [middle]
    assert ids(store) == {old, new}


def test_a_tagged_one_is_kept_too(tmp_path: Path) -> None:
    store, (old, middle, new) = three(tmp_path)
    store.label(old, tags=["baseline"])
    assert store.prune(retention_days=1, max_gb=None, now=NOW) == [middle, new]
    assert ids(store) == {old}


def test_by_size_removes_the_oldest_until_it_fits(tmp_path: Path) -> None:
    store, (old, middle, new) = three(tmp_path)
    total = store.size_bytes()
    budget_gb = (total * 0.5) / 1e9  # room for one of the three, a little more
    store.label(middle, label="keep me")
    removed = store.prune(retention_days=None, max_gb=budget_gb, now=NOW)
    assert removed == [old, new]  # the labelled middle one is skipped, not counted as gone
    assert ids(store) == {middle}
    assert store.prune(retention_days=None, max_gb=total / 1e9, now=NOW) == []


def test_size_after_age_counts_what_age_removed(tmp_path: Path) -> None:
    store, (old, middle, new) = three(tmp_path)
    one = store.size_bytes() / 3
    assert store.prune(retention_days=8, max_gb=(one * 1.5) / 1e9, now=NOW) == [old, middle]
    assert ids(store) == {new}


def test_dry_run_deletes_nothing(tmp_path: Path) -> None:
    store, (old, middle, new) = three(tmp_path)
    assert store.prune(retention_days=5, max_gb=0, dry_run=True, now=NOW) == [old, middle, new]
    assert ids(store) == {old, middle, new}
