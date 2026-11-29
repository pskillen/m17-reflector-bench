"""Helpers shared by the command modules: config, data dir, JSON output, exit codes."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import TextIO

from m17bench.config import Config, ConfigError, load_config
from m17bench.store.paths import default_config_path

EXIT_OK = 0
EXIT_NEGATIVE = 1  # the command worked and the answer is "no" (e.g. a recording that is not whole)
EXIT_ERROR = 2
EXIT_REFUSED = 3  # the transmit guard refused (arming or sending); the message names the refusal code


class CliError(Exception):
    """A user-facing error: printed to stderr, exit 2."""


def config_of(args: argparse.Namespace) -> Config:
    path = getattr(args, "config", None) or default_config_path()
    try:
        return load_config(Path(path))
    except ConfigError as exc:
        raise CliError(str(exc)) from None


def data_dir_of(args: argparse.Namespace, config: Config | None = None) -> Path:
    if getattr(args, "data", None):
        return Path(args.data).expanduser()
    return (config or config_of(args)).data_dir


def add_data_arg(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--data", metavar="DIR", help="data directory (default: from config, else the XDG data dir)")


def emit_json(obj: dict, out: TextIO | None = None) -> None:
    out = out or sys.stdout
    out.write(json.dumps(obj) + "\n")
    out.flush()


def error(message: str) -> int:
    print(f"m17bench: {message}", file=sys.stderr)
    return EXIT_ERROR
