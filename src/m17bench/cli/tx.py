"""Arming commands for the running daemon: ``arm``, ``disarm`` and ``stop``. A refusal exits 3 and names its code."""

from __future__ import annotations

import argparse
import sys

from m17bench.cli._common import EXIT_OK, EXIT_REFUSED, add_data_arg, emit_json
from m17bench.cli.apiclient import ApiError
from m17bench.cli.client import api_of, run


def register(subparsers: argparse._SubParsersAction) -> None:
    p = subparsers.add_parser("arm", help="arm sending for a while; links relink in talk mode (CONN)")
    p.add_argument("--minutes", type=float, help="how long to stay armed, 1 to 240 (default tx.arm_minutes)")
    p.add_argument(
        "--public-ok",
        metavar="HOST",
        nargs="+",
        default=None,
        help="reflector hosts off your LAN that you agree to send to (added to tx.public_ok and saved)",
    )
    add_data_arg(p)
    p.add_argument("--json", action="store_true", help="print the tx state object")
    p.set_defaults(func=run(refusals(cmd_arm)))

    for name, words in (
        ("disarm", "disarm sending now; links go back to listening"),
        ("stop", "end the stream being sent"),
    ):
        p = subparsers.add_parser(name, help=words)
        add_data_arg(p)
        p.add_argument("--json", action="store_true", help="print the tx state object")
        p.set_defaults(func=run(refusals(cmd_tx_action)), tx_action=name)


def refusals(func):
    """Turn a transmit refusal (409 with a ``refusal`` code) into exit 3; leave every other error to ``run``."""

    def wrapper(args: argparse.Namespace) -> int:
        try:
            return func(args)
        except ApiError as exc:
            if exc.refusal is None:
                raise
            if getattr(args, "json", False):
                emit_json({"refusal": exc.refusal, "error": str(exc)})
            print(f"m17bench: refused ({exc.refusal}): {exc}", file=sys.stderr)
            return EXIT_REFUSED

    return wrapper


def tx_line(state: dict) -> str:
    if state.get("armed"):
        when = state.get("armed_until_utc") or "-"
        return f"sending {state['state']}  until {when} ({state.get('remaining_s', 0):g} s)  as {state.get('callsign')}"
    return f"sending {state['state']}"


def _show(args: argparse.Namespace, state: dict) -> int:
    if args.json:
        emit_json(state)
    else:
        print(tx_line(state))
    return EXIT_OK


def cmd_arm(args: argparse.Namespace) -> int:
    body: dict = {}
    if args.minutes is not None:
        body["minutes"] = args.minutes
    if args.public_ok:
        body["public_ok"] = args.public_ok
    return _show(args, api_of(args).post("/api/tx/arm", body))


def cmd_tx_action(args: argparse.Namespace) -> int:
    return _show(args, api_of(args).post(f"/api/tx/{args.tx_action}"))
