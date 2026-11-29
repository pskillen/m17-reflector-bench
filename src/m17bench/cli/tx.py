"""Sending commands for the running daemon: ``arm``, ``disarm``, ``stop``, ``send`` and ``echo``. A refusal exits 3
and names its code."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from m17bench.cli._common import (
    EXIT_ERROR,
    EXIT_NEGATIVE,
    EXIT_OK,
    EXIT_REFUSED,
    CliError,
    add_data_arg,
    config_of,
    data_dir_of,
    emit_json,
)
from m17bench.cli.apiclient import ApiError
from m17bench.cli.client import api_of, run, wait_for_event

CLIP_SUFFIXES = (".wav", ".c2", ".bin")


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

    p = subparsers.add_parser("send", help="send a clip to a reflector module through the transmit guard (arm first)")
    p.add_argument(
        "clip", metavar="CLIP", help="builtin:NAME, rec:ID, a clip id (8+ digits), or a .wav, .c2 or .bin file"
    )
    p.add_argument("--to", dest="link", metavar="LINK", help="the link to send on (default: the only link)")
    p.add_argument(
        "--dst", metavar="CALL", help="DST callsign (default: the link's reflector module, e.g. 'M17-TST T')"
    )
    p.add_argument("--repeat", type=int, default=1, metavar="N", help="send the clip N times, 1 to 10 (default 1)")
    p.add_argument("--gap", type=float, metavar="S", help="seconds between passes (default and minimum 5)")
    p.add_argument("--meta", metavar="TEXT", help="META text to send with the stream (at most 52 bytes)")
    p.add_argument("--callsign", metavar="CALL", help="SRC for this send instead of operator_callsign")
    p.add_argument("--wait", action="store_true", help="wait for the send to finish and print its recording's report")
    p.add_argument("--timeout", type=float, default=120.0, help="with --wait: seconds to wait (default 120)")
    add_data_arg(p)
    p.add_argument("--json", action="store_true", help="print the send object (with --wait: the report)")
    p.set_defaults(func=run(refusals(cmd_send)))

    echo = subparsers.add_parser(
        "echo", help="delayed echo: replay your own streams through the guard (alone: show its state)"
    )
    add_data_arg(echo)
    echo.add_argument("--json", action="store_true", help="print the echo object")
    echo.set_defaults(func=run(cmd_echo), echo_command=None)
    sub = echo.add_subparsers(dest="echo_command", metavar="<subcommand>")
    for name, words in (("on", "turn echo on (it is off whenever the daemon starts)"), ("off", "turn echo off")):
        p = sub.add_parser(name, help=words)
        add_data_arg(p)
        p.add_argument("--json", action="store_true", help="print the echo object")
        p.set_defaults(func=run(cmd_echo))
    p = sub.add_parser("set", help="change echo settings (saved to the config)")
    p.add_argument("--delay", type=float, metavar="S", help="seconds from the stream's end to the replay, 0.5 to 60")
    p.add_argument(
        "--sources",
        metavar="CALL,...",
        help="callsigns to echo, comma-separated; an empty string means the operator callsign only",
    )
    p.add_argument("--max", type=float, metavar="S", help="longest stream to echo, at most tx.max_stream_s")
    p.add_argument("--target", metavar="LINK", help="link to replay on; an empty string means the stream's own link")
    p.add_argument("--meta", choices=("text", "keep"), help="META text 'ECHO <src>' (text) or the stream's own (keep)")
    add_data_arg(p)
    p.add_argument("--json", action="store_true", help="print the echo object")
    p.set_defaults(func=run(cmd_echo))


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


def _clip_spec(args: argparse.Namespace) -> str:
    """The clip spec to send: a file is added to the clip store first and sent by its id."""
    spec = args.clip.strip()
    if spec.startswith(("builtin:", "rec:")):
        return spec
    path = Path(spec).expanduser()
    if not (path.is_file() or path.suffix.lower() in CLIP_SUFFIXES):
        return spec
    from m17bench.codec import encoders
    from m17bench.store import ClipError, ClipStore

    config = config_of(args)
    encoder = None
    if path.suffix.lower() == ".wav":
        found = encoders(config)
        encoder = found[0] if found else None
    try:
        return ClipStore(data_dir_of(args, config)).add_file(path, encoder=encoder).id
    except ClipError as exc:
        raise CliError(str(exc)) from None


def send_line(info: dict) -> str:
    passes = f" x{info['passes']}" if info.get("passes", 1) > 1 else ""
    return (
        f"sending {info['send']}  {info['frames']} frames ({info['duration_s']:g} s){passes}  "
        f"on {info['link']} module {info['module']}  {info['src']} -> {info.get('dst') or '(reflector module)'}"
    )


def cmd_send(args: argparse.Namespace) -> int:
    from m17bench.cli.offline import report_in_words

    api = api_of(args)
    body = {
        "clip": _clip_spec(args),
        "link": args.link,
        "dst": args.dst,
        "repeat": args.repeat,
        "gap_s": args.gap,
        "meta_text": args.meta,
        "callsign": args.callsign,
    }
    body = {k: v for k, v in body.items() if v is not None}
    if not args.wait:
        info = api.post("/api/sends", body)
        if args.json:
            emit_json(info)
        else:
            print(send_line(info))
        return EXIT_OK

    started: dict = {}

    def post() -> None:
        started.update(api.post("/api/sends", body))
        if not args.json:
            print(send_line(started), flush=True)

    event = wait_for_event(
        api,
        types={"send_finished"},
        match=lambda e: bool(started) and e.get("send") == started["send"],
        timeout=args.timeout,
        on_subscribed=post,
    )
    if event is None:
        what = f"send {started['send']}" if started else "the send"
        raise CliError(f"{what} did not finish in {args.timeout:g} s (see `m17bench status`)")
    outcome = event["outcome"]
    if outcome == "refused":
        if args.json:
            emit_json({"send": event["send"], "refusal": event["refusal"], "error": event["error"]})
        print(f"m17bench: refused ({event['refusal']}): {event['error']}", file=sys.stderr)
        return EXIT_REFUSED
    for rec_id in event.get("recordings") or []:
        report = api.get(f"/api/recordings/{rec_id}/report")
        if args.json:
            emit_json(report)
        else:
            print(report_in_words(report))
    if outcome == "failed":
        print(f"m17bench: send {event['send']} failed: {event.get('error')}", file=sys.stderr)
        return EXIT_ERROR
    if outcome == "stopped":
        if not args.json:
            print(f"send {event['send']} stopped" + (f": {event['error']}" if event.get("error") else ""))
        return EXIT_NEGATIVE
    return EXIT_OK


def echo_line(echo: dict) -> str:
    sources = ", ".join(echo.get("sources") or []) or "the operator callsign"
    line = (
        f"echo {'on' if echo['enabled'] else 'off'}  {echo['state']}  delay {echo['delay_s']:g} s  "
        f"max {echo['max_s']:g} s  sources {sources}  meta {echo['meta']}"
    )
    if echo.get("target"):
        line += f"  on {echo['target']}"
    pending = echo.get("pending")
    if pending:
        line += f"\n  waiting: {pending['src']} on {pending['link']} ({pending['sid']}) in {pending['due_in_s']:g} s"
    return line


def cmd_echo(args: argparse.Namespace) -> int:
    api = api_of(args)
    command = args.echo_command
    if command is None:
        echo = api.get("/api/status")["echo"]
    elif command in ("on", "off"):
        echo = api.put("/api/echo", {"enabled": command == "on"})
    else:
        body: dict = {}
        if args.delay is not None:
            body["delay_s"] = args.delay
        if args.sources is not None:
            body["sources"] = [c.strip() for c in args.sources.split(",") if c.strip()]
        if args.max is not None:
            body["max_s"] = args.max
        if args.target is not None:
            body["target"] = args.target.strip() or None
        if args.meta is not None:
            body["meta"] = args.meta
        if not body:
            raise CliError("say what to change: --delay, --sources, --max, --target or --meta")
        echo = api.put("/api/echo", body)
    if args.json:
        emit_json(echo)
    else:
        print(echo_line(echo))
    return EXIT_OK
