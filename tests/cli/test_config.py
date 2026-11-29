"""Config loading: defaults, known fields, unknown keys kept on save, type errors."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from m17bench.config import ConfigError, load_config, save_config


def test_missing_file_gives_defaults(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    config = load_config(tmp_path / "none.json")
    assert config.operator_callsign is None and config.link_suffix == "B"
    assert config.data_dir == tmp_path / "xdg" / "m17-reflector-bench"
    assert config.capture == {"only_sources": []} and config.codec == {"c2fx_cli": None, "libcodec2": "auto"}


def test_fields_and_unknown_keys_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    raw = {"operator_callsign": "N0CALL", "data_dir": str(tmp_path / "d"), "capture": {"only_sources": ["AB1CD"]},
           "links": [{"id": "x"}]}  # fmt: skip
    path.write_text(json.dumps(raw))
    config = load_config(path)
    assert config.operator_callsign == "N0CALL" and config.data_dir == tmp_path / "d"
    assert config.capture["only_sources"] == ["AB1CD"] and config.extra == {"links": [{"id": "x"}]}
    save_config(config, path)
    assert json.loads(path.read_text())["links"] == [{"id": "x"}]


@pytest.mark.parametrize("text", ["{", "[]", '{"link_suffix": 3}', '{"capture": {"only_sources": "AB1CD"}}'])
def test_bad_config_raises(tmp_path: Path, text: str) -> None:
    path = tmp_path / "config.json"
    path.write_text(text)
    with pytest.raises(ConfigError):
        load_config(path)
