"""Which decoders and encoders this machine has: the c2fx CLI first, then a system libcodec2."""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING

from m17bench.codec.base import Decoder, Encoder
from m17bench.codec.c2fx_cli import C2fxCli
from m17bench.codec.libcodec2 import LibCodec2

if TYPE_CHECKING:  # config imports the store, which imports the codec package: keep this import out of runtime
    from m17bench.config import Config

ENV_C2FX_CLI = "M17BENCH_C2FX_CLI"


def _c2fx_dir(cfg: Config) -> str | None:
    return os.environ.get(ENV_C2FX_CLI) or cfg.codec.get("c2fx_cli") or None


def _libcodec2_setting(cfg: Config) -> str | None:
    """``None`` when turned off, ``""`` for "find it", else a library path."""
    value = cfg.codec.get("libcodec2", "auto")
    if value in (None, False, "off", "none", ""):
        return None
    return "" if value == "auto" else str(value)


def _probe(cfg: Config) -> list[tuple[str, Decoder | None, str | None, str | None]]:
    """``(name, backend, path, why_not)`` for each backend, in preference order."""
    out: list[tuple[str, Decoder | None, str | None, str | None]] = []
    build_dir = _c2fx_dir(cfg)
    if build_dir is None:
        out.append(("c2fx", None, None, f"set codec.c2fx_cli in the config or {ENV_C2FX_CLI}"))
    else:
        cli = C2fxCli(Path(build_dir))
        why = cli.missing()
        out.append(("c2fx", None if why else cli, str(cli.build_dir), why))
    setting = _libcodec2_setting(cfg)
    if setting is None:
        out.append(("libcodec2", None, None, "turned off in the config (codec.libcodec2)"))
    else:
        lib, why = LibCodec2.probe(setting or None)
        out.append(("libcodec2", lib, lib.path if lib else (setting or None), why))
    return out


def available(cfg: Config) -> list[Decoder]:
    """The usable decoders, preferred first."""
    return [backend for _, backend, _, _ in _probe(cfg) if backend is not None]


def encoders(cfg: Config) -> list[Encoder]:
    """The usable encoders, preferred first (every backend found both decodes and encodes)."""
    return [backend for backend in available(cfg) if isinstance(backend, Encoder)]


def describe(cfg: Config) -> list[dict]:
    """One entry per known backend: ``name``, ``found``, ``version``, ``path``, ``why_not``."""
    return [
        {
            "name": name,
            "found": backend is not None,
            "version": backend.version if backend is not None else None,
            "path": path,
            "why_not": why,
        }
        for name, backend, path, why in _probe(cfg)
    ]
