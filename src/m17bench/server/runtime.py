"""Addresses, the pairing URL and ``<data>/daemon.json``, the record of the running daemon.

``authority_host`` and ``pairing_url`` are lifted from the owner's mm9pdy-sdr-workbench (``workbench/server/runtime.py``,
commit b0ceac0), and ``bind_address`` from ``_bind_address`` in its ``workbench/cli.py``.
"""

from __future__ import annotations

import ipaddress
import json
import os
from datetime import UTC, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urlencode

from m17bench.netaddr import is_lan_or_loopback

DAEMON_JSON = "daemon.json"
PLAIN_HTTP_LAN = "plain HTTP on a LAN address sends the token unencrypted"


class BindError(ValueError):
    """A listen address the daemon refuses."""


def bind_address(value: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    """``value`` as one numeric loopback or private address to listen on, or ``BindError`` in plain words.

    Refuses every-interface addresses (``*``, empty, ``0.0.0.0``, ``::``), names, scoped or IPv4-mapped IPv6, and
    anything outside ``netaddr.LAN_NETWORKS`` (the ranges the bench CA can vouch for).
    """
    wildcard_error = "refusing to listen on every interface: name one LAN address, e.g. --lan 192.168.1.20"
    if value in ("*", ""):
        raise BindError(wildcard_error)
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        raise BindError(f"use a numeric LAN or loopback address: {value}") from None
    if address.is_unspecified:
        raise BindError(wildcard_error)
    if isinstance(address, ipaddress.IPv6Address) and (address.scope_id or address.ipv4_mapped):
        raise BindError(f"use an unscoped IPv6 address or a native IPv4 address: {value}")
    if not is_lan_or_loopback(str(address)):
        raise BindError(f"refusing to listen on {value}: use a private LAN or loopback address")
    return address


def authority_host(host: str) -> str:
    return f"[{host}]" if ":" in host else host


def pairing_url(host: str, port: int, token: str, *, tls: bool = False) -> str:
    return f"{'https' if tls else 'http'}://{authority_host(host)}:{port}/?{urlencode({'t': token})}"


def public_pairing_url(public_url: str, token: str) -> str:
    """The pairing link on ``http.public_url`` (already normalised: it ends with a slash)."""
    return f"{public_url}?{urlencode({'t': token})}"


def write_daemon_json(
    data_dir: Path,
    host: str,
    port: int,
    *,
    tls: bool = False,
    ca: Path | None = None,
    started_utc: str | None = None,
    public_url: str | None = None,
    auth: str = "token",
) -> dict:
    """Write ``daemon.json`` atomically, mode 0600: ``pid``, ``host``, ``port``, ``tls``, ``ca`` (the CA certificate's
    path when serving HTTPS, else null), ``started_utc``, ``public_url`` (as served, or null), ``auth`` (``http.auth`` as served)."""
    state = {
        "pid": os.getpid(),
        "host": host,
        "port": port,
        "tls": tls,
        "ca": str(ca) if ca is not None else None,
        "started_utc": started_utc or datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "public_url": public_url,
        "auth": auth,
    }
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=data_dir, prefix=".daemon-", delete=False) as temp:
        path = Path(temp.name)
        try:
            os.fchmod(temp.fileno(), 0o600)
            json.dump(state, temp)
            temp.write("\n")
            temp.flush()
            os.replace(path, Path(data_dir) / DAEMON_JSON)
        finally:
            path.unlink(missing_ok=True)
    return state


def read_daemon_json(data_dir: Path) -> dict | None:
    """The record, when it is readable and well formed; else ``None``."""
    try:
        state = json.loads((Path(data_dir) / DAEMON_JSON).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(state, dict):
        return None
    pid, host, port = state.get("pid"), state.get("host"), state.get("port")
    if type(pid) is not int or pid <= 0 or not isinstance(host, str) or type(port) is not int:
        return None
    return state


def live_daemon(data_dir: Path) -> dict | None:
    """The record when the pid it names is a live process; ``None`` when there is none or it is stale."""
    state = read_daemon_json(data_dir)
    if state is None:
        return None
    try:
        os.kill(state["pid"], 0)
    except ProcessLookupError:
        return None
    except PermissionError:
        pass  # alive, owned by someone else
    return state


def remove_daemon_json(data_dir: Path) -> None:
    """Remove the record if this process wrote it."""
    state = read_daemon_json(data_dir)
    if state is not None and state["pid"] == os.getpid():
        (Path(data_dir) / DAEMON_JSON).unlink(missing_ok=True)
