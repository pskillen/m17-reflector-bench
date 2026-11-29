"""The bench's JSON config file (default ``~/.config/m17-reflector-bench/config.json``).

A missing file gives the defaults. Keys this version does not know are kept and written back on save.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from m17bench.store.paths import default_data_dir

_KNOWN = ("operator_callsign", "link_suffix", "data_dir", "capture", "codec")


class ConfigError(ValueError):
    """A config file that cannot be read or has a field of the wrong type."""


def _default_capture() -> dict:
    return {"only_sources": []}


def _default_codec() -> dict:
    return {"c2fx_cli": None, "libcodec2": "auto"}


@dataclass
class Config:
    operator_callsign: str | None = None
    link_suffix: str = "B"
    data_dir: Path = field(default_factory=default_data_dir)
    capture: dict = field(default_factory=_default_capture)
    codec: dict = field(default_factory=_default_codec)
    extra: dict[str, Any] = field(default_factory=dict)  # unknown keys, kept on save

    def to_json(self) -> dict:
        return {
            **self.extra,
            "operator_callsign": self.operator_callsign,
            "link_suffix": self.link_suffix,
            "data_dir": str(self.data_dir),
            "capture": self.capture,
            "codec": self.codec,
        }


def _expect(raw: dict, key: str, kinds: tuple[type, ...], path: Path) -> Any:
    value = raw[key]
    if not isinstance(value, kinds):
        names = " or ".join("null" if k is type(None) else k.__name__ for k in kinds)
        raise ConfigError(f"{path}: {key} must be {names}")
    return value


def load_config(path: Path) -> Config:
    path = Path(path)
    if not path.exists():
        return Config()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ConfigError(f"{path}: {exc}") from None
    if not isinstance(raw, dict):
        raise ConfigError(f"{path}: the config must be a JSON object")
    config = Config(extra={k: v for k, v in raw.items() if k not in _KNOWN})
    if "operator_callsign" in raw:
        config.operator_callsign = _expect(raw, "operator_callsign", (str, type(None)), path)
    if "link_suffix" in raw:
        config.link_suffix = _expect(raw, "link_suffix", (str,), path)
    if "data_dir" in raw:
        config.data_dir = Path(_expect(raw, "data_dir", (str,), path)).expanduser()
    if "capture" in raw:
        config.capture = {**_default_capture(), **_expect(raw, "capture", (dict,), path)}
        if not isinstance(config.capture["only_sources"], list):
            raise ConfigError(f"{path}: capture.only_sources must be a list of callsigns")
    if "codec" in raw:
        config.codec = {**_default_codec(), **_expect(raw, "codec", (dict,), path)}
    return config


def save_config(config: Config, path: Path) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(config.to_json(), indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)
