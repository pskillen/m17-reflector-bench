"""Command-line entry point.

Each command group lives in its own module under ``m17bench.cli`` and exposes ``register(subparsers)``; add it to
``COMMAND_MODULES`` to wire it in.
"""

from __future__ import annotations

import argparse
from collections.abc import Sequence

from m17bench.cli import access, capture, client, clips, codec, offline, serve, tx
from m17bench.version import __version__

COMMAND_MODULES: list = [capture, offline, codec, clips, serve, client, access, tx]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="m17bench", description="M17 reflector bench")
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument(
        "--config", metavar="FILE", help="config file (default ~/.config/m17-reflector-bench/config.json)"
    )
    subparsers = parser.add_subparsers(dest="command", metavar="<command>")
    for module in COMMAND_MODULES:
        module.register(subparsers)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code or 0)
    handler = getattr(args, "func", None)
    if handler is None:
        parser.print_help()
        return 0
    return int(handler(args) or 0)
