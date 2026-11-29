"""Addresses, the pairing URL and ``<data>/daemon.json``, the record of the running daemon.

``authority_host`` and ``pairing_url`` are lifted from the owner's mm9pdy-sdr-workbench
(``workbench/server/runtime.py``, commit b0ceac0).
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urlencode

DAEMON_JSON = "daemon.json"


def authority_host(host: str) -> str:
    return f"[{host}]" if ":" in host else host


def pairing_url(host: str, port: int, token: str, *, tls: bool = False) -> str:
    return f"{'https' if tls else 'http'}://{authority_host(host)}:{port}/?{urlencode({'t': token})}"


def write_daemon_json(
    data_dir: Path, host: str, port: int, *, tls: bool = False, started_utc: str | None = None
) -> dict:
    """Write ``daemon.json`` atomically, mode 0600: ``pid``, ``host``, ``port``, ``tls``, ``started_utc``."""
    state = {
        "pid": os.getpid(),
        "host": host,
        "port": port,
        "tls": tls,
        "started_utc": started_utc or datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z"),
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
