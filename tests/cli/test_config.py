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
    assert config.capture == {"only_sources": [], "retention_days": None, "max_gb": None} and config.codec == {
        "c2fx_cli": None,
        "libcodec2": "auto",
    }


def test_fields_and_unknown_keys_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    raw = {"operator_callsign": "N0CALL", "data_dir": str(tmp_path / "d"), "capture": {"only_sources": ["AB1CD"]},
           "future": [{"id": "x"}]}  # fmt: skip
    path.write_text(json.dumps(raw))
    config = load_config(path)
    assert config.operator_callsign == "N0CALL" and config.data_dir == tmp_path / "d"
    assert config.capture["only_sources"] == ["AB1CD"] and config.extra == {"future": [{"id": "x"}]}
    save_config(config, path)
    assert json.loads(path.read_text())["future"] == [{"id": "x"}]
    assert path.stat().st_mode & 0o777 == 0o600


def test_links_and_http_get_defaults(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"links": [{"id": "m17-tst", "host": "127.0.0.1", "module": "t"}]}))
    config = load_config(path)
    assert config.links == [
        {"id": "m17-tst", "kind": "client", "host": "127.0.0.1", "port": 17000, "module": "T", "capture": True,
         "enabled": True, "lstn_fallback": True}
    ]  # fmt: skip
    assert config.http == {"bind": "127.0.0.1", "port": 8770, "tls": "auto"}
    save_config(config, path)
    assert load_config(path).links == config.links


@pytest.mark.parametrize(
    "text",
    [
        "{",
        "[]",
        '{"link_suffix": 3}',
        '{"capture": {"only_sources": "AB1CD"}}',
        '{"links": [{"id": "x"}]}',
        '{"links": [{"id": "Bad Id", "host": "h", "module": "A"}]}',
        '{"links": [{"id": "a", "host": "h", "module": "AB"}]}',
        '{"links": [{"id": "a", "host": "h", "module": "A"}, {"id": "a", "host": "h", "module": "B"}]}',
        '{"http": {"port": "x"}}',
        '{"http": {"tls": "yes"}}',
        '{"capture": {"retention_days": "7"}}',
        '{"capture": {"retention_days": 1.5}}',
        '{"capture": {"max_gb": -1}}',
        '{"links": [{"id": "a", "host": "h", "module": "A", "lstn_fallback": "no"}]}',
        '{"tx": []}',
        '{"tx": {"arm_minutes": 0}}',
        '{"tx": {"arm_minutes": 241}}',
        '{"tx": {"max_stream_s": 121}}',
        '{"tx": {"max_stream_s": true}}',
        '{"tx": {"public_ok": "m17.example.org"}}',
        '{"tx": {"public_ok": [""]}}',
    ],
)
def test_bad_config_raises(tmp_path: Path, text: str) -> None:
    path = tmp_path / "config.json"
    path.write_text(text)
    with pytest.raises(ConfigError):
        load_config(path)


def test_tx_defaults_and_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    assert load_config(path).tx == {"arm_minutes": 30, "max_stream_s": 30, "public_ok": []}
    path.write_text(json.dumps({"tx": {"max_stream_s": 10, "public_ok": ["m17.example.org"]}}))
    config = load_config(path)
    assert config.tx == {"arm_minutes": 30, "max_stream_s": 10, "public_ok": ["m17.example.org"]}
    save_config(config, path)
    assert json.loads(path.read_text())["tx"] == config.tx
    assert "armed" not in json.dumps(json.loads(path.read_text())["tx"])
