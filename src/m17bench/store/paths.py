"""Where the bench keeps its data, and a guard for paths below a root.

``inside`` and ``PathError`` are lifted from the owner's mm9pdy-sdr-workbench (``workbench/store/paths.py``).
"""

from __future__ import annotations

import os
from pathlib import Path

APP_DIR = "m17-reflector-bench"


class PathError(ValueError):
    pass


def default_data_dir() -> Path:
    """``$XDG_DATA_HOME/m17-reflector-bench``, else ``~/.local/share/m17-reflector-bench``."""
    xdg = os.environ.get("XDG_DATA_HOME")
    base = Path(xdg) if xdg else Path.home() / ".local" / "share"
    return base / APP_DIR


def default_config_path() -> Path:
    return Path.home() / ".config" / APP_DIR / "config.json"


def inside(root: Path, path: Path) -> Path:
    """Resolve a path below the root without following symlinks inside it."""
    target = root.absolute() / path
    try:
        relative = target.relative_to(root.absolute())
    except ValueError:
        raise PathError("Path is outside its root") from None

    base = root.resolve()
    current = base
    for part in relative.parts:
        current = current.parent if part == ".." else current / part
        if not current.is_relative_to(base):
            raise PathError("Path is outside its root")
        if current.is_symlink():
            raise PathError("Symbolic links are not allowed")
    return current
