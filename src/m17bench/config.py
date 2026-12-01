"""The bench's JSON config file (default ``~/.config/m17-reflector-bench/config.json``).

A missing file gives the defaults. Keys this version does not know are kept and written back on save.
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from m17bench.store.paths import default_data_dir

_KNOWN = ("operator_callsign", "link_suffix", "data_dir", "capture", "codec", "links", "http", "tx", "echo")
DEFAULT_REFLECTOR_PORT = 17000
DEFAULT_HTTP_PORT = 8770
TLS_SETTINGS = ("auto", "on", "off")
AUTH_MODES = ("token", "cloudflare", "off")
DEFAULT_COOKIE_DAYS = 365


class ConfigError(ValueError):
    """A config file that cannot be read or has a field of the wrong type."""


def _default_capture() -> dict:
    return {"only_sources": [], "retention_days": None, "max_gb": None}


def _default_codec() -> dict:
    return {"c2fx_cli": None, "libcodec2": "auto"}


def _default_http() -> dict:
    return {"bind": "127.0.0.1", "port": DEFAULT_HTTP_PORT, "tls": "auto"}


_PUBLIC_HOST_RE = re.compile(r"(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,61}[a-z0-9]")
_PUBLIC_SEGMENT_RE = re.compile(r"[A-Za-z0-9_~-][A-Za-z0-9._~-]*")


def normalise_public_url(value: Any) -> str | None:
    """``http.public_url`` as ``https://host[:port]/base/`` (host in lower case, port 443 dropped, one trailing slash),
    or ``None`` when unset. Raises ``ConfigError``. Only ``https`` and a DNS name with a dot are accepted: an address
    or ``localhost`` would make a local request look public, or the other way about."""
    if value is None:
        return None
    wrong = ConfigError(
        "http.public_url must be an https URL with a host name and an optional path, like https://host.example/m17/"
    )
    if not isinstance(value, str) or not value.isascii() or any(ch <= " " or ch in "?#@\\%" for ch in value):
        raise wrong
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        raise wrong from None
    host = parts.hostname or ""
    if parts.scheme != "https" or not _PUBLIC_HOST_RE.fullmatch(host) or host.endswith(".localhost") or port == 0:
        raise wrong
    segments = parts.path.removeprefix("/").removesuffix("/")
    if segments and not all(_PUBLIC_SEGMENT_RE.fullmatch(s) for s in segments.split("/")):
        raise wrong
    authority = host if port in (None, 443) else f"{host}:{port}"
    return f"https://{authority}/" + (f"{segments}/" if segments else "")


_TEAM_RE = re.compile(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?")
_ACCESS_SUFFIX = ".cloudflareaccess.com"


def normalise_team(value: Any) -> str:
    """``http.cloudflare.team`` as the bare team name: ``team``, ``team.cloudflareaccess.com`` and
    ``https://team.cloudflareaccess.com/`` all give ``team``. Raises ``ConfigError``."""
    wrong = ConfigError(
        "http.cloudflare.team must be your Cloudflare Zero Trust team name, as in <team>.cloudflareaccess.com"
    )
    if not isinstance(value, str):
        raise wrong
    team = value.strip().lower().removeprefix("https://").rstrip("/").removesuffix(_ACCESS_SUFFIX)
    if not _TEAM_RE.fullmatch(team):
        raise wrong
    return team


@dataclass(frozen=True)
class HttpAuth:
    """How a public request proves who it is (``http.auth``): ``mode`` is one of ``AUTH_MODES``; ``team`` and ``aud``
    are set only for ``cloudflare``; ``cookie_days`` is the pairing cookie's lifetime."""

    mode: str = "token"
    team: str | None = None
    aud: str | None = None
    cookie_days: float = DEFAULT_COOKIE_DAYS


def http_auth(http: dict) -> HttpAuth:
    """``http.auth``, ``http.cloudflare`` and ``http.cookie_days`` checked and normalised. Raises ``ConfigError``:
    an unknown mode, or ``cloudflare`` without both ``team`` and ``aud``."""
    mode = http.get("auth", "token")
    if mode not in AUTH_MODES:
        raise ConfigError("http.auth must be token, cloudflare or off")
    days = http.get("cookie_days", DEFAULT_COOKIE_DAYS)
    if not _number(days) or not 0 < days <= 3650:
        raise ConfigError("http.cookie_days must be a number above 0 and at most 3650")
    cloudflare = http.get("cloudflare")
    if cloudflare is not None and not isinstance(cloudflare, dict):
        raise ConfigError('http.cloudflare must be a JSON object: {"team": ..., "aud": ...}')
    cloudflare = cloudflare or {}
    if mode != "cloudflare":
        return HttpAuth(mode=mode, cookie_days=days)
    if not cloudflare.get("team") or not cloudflare.get("aud"):
        raise ConfigError(
            "http.auth is cloudflare: set http.cloudflare.team (your <team>.cloudflareaccess.com) and "
            "http.cloudflare.aud (the Access application's AUD tag)"
        )
    aud = cloudflare["aud"]
    if not isinstance(aud, str) or not aud.strip() or not aud.strip().isascii():
        raise ConfigError("http.cloudflare.aud must be the Access application's AUD tag")
    return HttpAuth(mode=mode, team=normalise_team(cloudflare["team"]), aud=aud.strip(), cookie_days=days)


def normalise_capture(raw: Any) -> dict:
    """Capture settings with their defaults filled in and every field checked. Raises ``ConfigError``.

    ``only_sources`` a list of callsigns (stored trimmed; empty: every source); ``retention_days`` a whole number,
    0 or more, or null; ``max_gb`` a number, 0 or more, or null. Unknown fields are kept."""
    if not isinstance(raw, dict):
        raise ConfigError("capture must be a JSON object")
    capture = {**_default_capture(), **raw}
    sources = capture["only_sources"]
    if not isinstance(sources, list) or not all(isinstance(s, str) and s.strip() for s in sources):
        raise ConfigError("capture.only_sources must be a list of callsigns")
    capture["only_sources"] = list(dict.fromkeys(s.strip() for s in sources))
    for key in ("retention_days", "max_gb"):
        value = capture[key]
        kinds = (int,) if key == "retention_days" else (int, float)
        if value is not None and (isinstance(value, bool) or not isinstance(value, kinds) or value < 0):
            what = "a whole number" if key == "retention_days" else "a number"
            raise ConfigError(f"capture.{key} must be {what}, 0 or more, or null")
    return capture


TX_RANGES = {"arm_minutes": (1, 240), "max_stream_s": (1, 120)}


def check_tx_setting(key: str, value: Any) -> None:
    """Raise ``ConfigError`` unless ``value`` is in range for ``tx.<key>`` (``TX_RANGES``)."""
    low, high = TX_RANGES[key]
    if not _number(value) or not low <= value <= high:
        raise ConfigError(f"tx.{key} must be a number from {low} to {high}")


def default_tx() -> dict:
    """Transmit settings. Arming is never stored: the bench always starts disarmed."""
    return {"arm_minutes": 30, "max_stream_s": 30, "public_ok": []}


ECHO_META = ("text", "keep")


def default_echo() -> dict:
    """Delayed echo settings. Whether echo is on is never stored: the bench always starts with echo off."""
    return {"delay_s": 2.0, "sources": [], "max_s": 20, "target": None, "meta": "text"}


def _number(value: Any) -> bool:
    return not isinstance(value, bool) and isinstance(value, int | float)


def normalise_echo(raw: Any, *, max_stream_s: float) -> dict:
    """Echo settings with their defaults filled in and every field checked; ``enabled`` is dropped (never stored).
    Raises ``ConfigError`` in plain words. Unknown fields are kept.

    ``delay_s`` 0.5 to 60; ``sources`` a list of callsigns (empty: the operator callsign only; ``*`` is refused);
    ``max_s`` above 0 and at most ``tx.max_stream_s``; ``target`` a link id or null (the link the stream came from);
    ``meta`` ``text`` (META text ``ECHO <src>``) or ``keep`` (the stream's own META field)."""
    if not isinstance(raw, dict):
        raise ConfigError("echo must be a JSON object")
    echo = {**default_echo(), **raw}
    echo.pop("enabled", None)
    if not _number(echo["delay_s"]) or not 0.5 <= echo["delay_s"] <= 60:
        raise ConfigError("echo.delay_s must be a number from 0.5 to 60")
    sources = echo["sources"]
    if not isinstance(sources, list) or not all(isinstance(s, str) and s.strip() for s in sources):
        raise ConfigError("echo.sources must be a list of callsigns")
    if any(s.strip() == "*" for s in sources):
        raise ConfigError("echo.sources: '*' is only for the reflector listener, not built yet: name the callsigns")
    echo["sources"] = list(dict.fromkeys(s.strip().upper() for s in sources))
    if not _number(echo["max_s"]) or not 0 < echo["max_s"] <= max_stream_s:
        raise ConfigError(f"echo.max_s must be a number above 0 and at most tx.max_stream_s ({max_stream_s:g})")
    target = echo["target"]
    if target is not None and (not isinstance(target, str) or not _LINK_ID_RE.fullmatch(target)):
        raise ConfigError("echo.target must be a link id or null")
    if echo["meta"] not in ECHO_META:
        raise ConfigError("echo.meta must be text or keep")
    return echo


def resolve_tls(setting: str, bind: str) -> bool:
    """Whether a listener on ``bind`` serves HTTPS: ``auto`` is on for a LAN address and off for loopback.

    Lifted from the owner's mm9pdy-sdr-workbench (``workbench/config.py``, commit b0ceac0).
    """
    if setting != "auto":
        return setting == "on"
    try:
        return not ipaddress.ip_address(bind).is_loopback
    except ValueError:
        return False


_LINK_ID_RE = re.compile(r"[a-z0-9][a-z0-9._-]{0,47}")


def link_defaults() -> dict:
    return {"kind": "client", "port": DEFAULT_REFLECTOR_PORT, "capture": True, "enabled": True, "lstn_fallback": True}


def normalise_link(raw: Any) -> dict:
    """A link entry with its defaults filled in and every field checked. Raises ``ConfigError`` in plain words.

    Fields: ``id`` (lower-case letters, digits, ``.``, ``_``, ``-``), ``kind`` (``client``), ``host``, ``port``,
    ``module`` (one letter A-Z), ``capture``, ``enabled`` and ``lstn_fallback`` (send ``CONN`` when the reflector
    refuses ``LSTN``). Unknown fields are kept.
    """
    if not isinstance(raw, dict):
        raise ConfigError("a link must be a JSON object")
    link = {**link_defaults(), **raw}
    if not isinstance(link.get("id"), str) or not _LINK_ID_RE.fullmatch(link["id"]):
        raise ConfigError("a link id is 1-48 lower-case letters, digits, '.', '_' or '-'")
    if link["kind"] != "client":
        raise ConfigError(f"link {link['id']}: kind must be client")
    if not isinstance(link.get("host"), str) or not link["host"].strip():
        raise ConfigError(f"link {link['id']}: host is required")
    link["host"] = link["host"].strip()
    port = link["port"]
    if type(port) is not int or not 0 < port <= 65535:
        raise ConfigError(f"link {link['id']}: port must be a number from 1 to 65535")
    module = link.get("module")
    if not isinstance(module, str) or len(module.strip()) != 1 or not "A" <= module.strip().upper() <= "Z":
        raise ConfigError(f"link {link['id']}: module is one letter A-Z")
    link["module"] = module.strip().upper()
    for key in ("capture", "enabled", "lstn_fallback"):
        if not isinstance(link[key], bool):
            raise ConfigError(f"link {link['id']}: {key} must be true or false")
    return link


@dataclass
class Config:
    operator_callsign: str | None = None
    link_suffix: str = "B"
    data_dir: Path = field(default_factory=default_data_dir)
    capture: dict = field(default_factory=_default_capture)
    codec: dict = field(default_factory=_default_codec)
    links: list[dict] = field(default_factory=list)
    http: dict = field(default_factory=_default_http)
    tx: dict = field(default_factory=default_tx)
    echo: dict = field(default_factory=default_echo)
    extra: dict[str, Any] = field(default_factory=dict)  # unknown keys, kept on save

    def to_json(self) -> dict:
        return {
            **self.extra,
            "operator_callsign": self.operator_callsign,
            "link_suffix": self.link_suffix,
            "data_dir": str(self.data_dir),
            "capture": self.capture,
            "codec": self.codec,
            "links": self.links,
            "http": self.http,
            "tx": self.tx,
            "echo": self.echo,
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
        try:
            config.capture = normalise_capture(_expect(raw, "capture", (dict,), path))
        except ConfigError as exc:
            raise ConfigError(f"{path}: {exc}") from None
    if "codec" in raw:
        config.codec = {**_default_codec(), **_expect(raw, "codec", (dict,), path)}
    if "links" in raw:
        links = []
        for entry in _expect(raw, "links", (list,), path):
            try:
                links.append(normalise_link(entry))
            except ConfigError as exc:
                raise ConfigError(f"{path}: {exc}") from None
        ids = [link["id"] for link in links]
        if len(set(ids)) != len(ids):
            raise ConfigError(f"{path}: link ids must be unique")
        config.links = links
    if "http" in raw:
        config.http = {**_default_http(), **_expect(raw, "http", (dict,), path)}
        port = config.http["port"]
        if type(port) is not int or not 0 <= port <= 65535:
            raise ConfigError(f"{path}: http.port must be a number from 0 to 65535")
        if not isinstance(config.http["bind"], str):
            raise ConfigError(f"{path}: http.bind must be an address")
        if config.http["tls"] not in TLS_SETTINGS:
            raise ConfigError(f"{path}: http.tls must be auto, on or off")
        if not isinstance(config.http.get("allow_plain_http", False), bool):
            raise ConfigError(f"{path}: http.allow_plain_http must be true or false")
        if not isinstance(config.http.get("public_allow_transmit", False), bool):
            raise ConfigError(f"{path}: http.public_allow_transmit must be true or false")
        try:
            normalise_public_url(config.http.get("public_url"))
            http_auth(config.http)
        except ConfigError as exc:
            raise ConfigError(f"{path}: {exc}") from None
    if "tx" in raw:
        config.tx = {**default_tx(), **_expect(raw, "tx", (dict,), path)}
        for key in TX_RANGES:
            try:
                check_tx_setting(key, config.tx[key])
            except ConfigError as exc:
                raise ConfigError(f"{path}: {exc}") from None
        hosts = config.tx["public_ok"]
        if not isinstance(hosts, list) or not all(isinstance(h, str) and h.strip() for h in hosts):
            raise ConfigError(f"{path}: tx.public_ok must be a list of reflector hosts")
    if "echo" in raw:
        try:
            config.echo = normalise_echo(raw["echo"], max_stream_s=config.tx["max_stream_s"])
        except ConfigError as exc:
            raise ConfigError(f"{path}: {exc}") from None
    return config


def save_config(config: Config, path: Path) -> None:
    """Write the config atomically (a temporary file renamed over it), mode 0600."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix="." + path.name + ".", suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(config.to_json(), indent=2) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
