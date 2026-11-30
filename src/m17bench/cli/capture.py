"""``m17bench capture``: link listen-only to one reflector module and record every stream, in the foreground."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import signal
import sys
from typing import TextIO

from m17bench.cli._common import EXIT_ERROR, EXIT_OK, CliError, add_data_arg, config_of, data_dir_of, emit_json, error
from m17bench.codec import available, make_derive
from m17bench.daemon import DaemonError, EventHub, LinkRuntime, status_json
from m17bench.links.base import LinkState, LinkStatus
from m17bench.links.client import CallsignError, link_callsign
from m17bench.store.recordings import Recording, RecordingStore

POLL_S = 0.2
_LINK_FIELDS = (
    "state",
    "mode",
    "host",
    "port",
    "module",
    "callsign",
    "designation",
    "relinks",
    "refused_reason",
    "fallback_reason",
)


def register(subparsers: argparse._SubParsersAction) -> None:
    p = subparsers.add_parser(
        "capture",
        help="link to a reflector module (listen-only) and record its streams; `capture on|off` controls the daemon",
    )
    p.add_argument(
        "toggle", nargs="?", choices=("on", "off"), help="turn the running daemon's recording on or off (no --host)"
    )
    p.add_argument("--link", metavar="ID", help="with on|off: only this link (default: every link)")
    p.add_argument("--host", help="reflector host name or address (foreground capture)")
    p.add_argument("--port", type=int, default=17000)
    p.add_argument("--module", help="module letter A-Z (foreground capture)")
    p.add_argument("--callsign", help="your callsign (default: operator_callsign in config)")
    p.add_argument("--suffix", help="the one-letter link suffix (default: link_suffix in config, else B)")
    p.add_argument(
        "--no-lstn-fallback",
        dest="lstn_fallback",
        action="store_false",
        help="stay listen-only: give up if the reflector refuses LSTN instead of linking with CONN",
    )
    add_data_arg(p)
    p.add_argument("--only-sources", metavar="CALL,...", help="keep only streams from these source callsigns")
    p.add_argument("--json", action="store_true", help="one NDJSON object per event")
    p.set_defaults(func=cmd_capture)


def cmd_capture(args: argparse.Namespace) -> int:
    if args.toggle is not None:
        from m17bench.cli.client import cmd_capture_toggle, run

        if args.host or args.module:
            return error("`capture on|off` controls the daemon and takes no --host or --module")
        return run(cmd_capture_toggle)(args)
    if args.link:
        return error("--link goes with `capture on|off`")
    if not args.host or not args.module:
        return error("capture needs --host and --module (or `capture on|off` to control the daemon)")
    try:
        return asyncio.run(run_capture(args))
    except CliError as exc:
        return error(str(exc))


def recording_line(rec: Recording) -> str:
    c = rec.card
    return f"{rec.id}  {c['src']} → {c['dst']}  {c['frames']} frames  {'whole' if c['whole'] else 'not whole'}"


async def run_capture(args: argparse.Namespace, *, stop: asyncio.Event | None = None, out: TextIO | None = None) -> int:
    """Run until ``stop`` is set (SIGINT/SIGTERM set it when no event is passed). Raises ``CliError``."""
    out = out or sys.stdout
    config = config_of(args)
    operator = args.callsign or config.operator_callsign
    if not operator:
        raise CliError("set a callsign: --callsign or operator_callsign in config")
    try:
        link_callsign(operator, args.suffix or config.link_suffix)  # check it before linking
    except CallsignError as exc:
        raise CliError(str(exc)) from None
    module = args.module.upper()
    if len(module) != 1 or not "A" <= module <= "Z":
        raise CliError(f"a module is one letter A-Z, got {args.module!r}")
    if args.only_sources is not None:
        only = {s.strip().upper() for s in args.only_sources.split(",") if s.strip()}
    else:
        only = {str(s).upper() for s in config.capture.get("only_sources", [])}
    config.operator_callsign = operator
    if args.suffix:
        config.link_suffix = args.suffix
    config.capture = {**config.capture, "only_sources": sorted(only)}

    store = RecordingStore(data_dir_of(args, config))
    decoders = available(config)
    if not decoders:
        print("m17bench: no decoder found; recordings will have no WAV (see `m17bench decoders`)", file=sys.stderr)

    def on_recording(rec: Recording) -> None:
        if args.json:
            emit_json({"event": "recording", "report": rec.report}, out)
        else:
            print(recording_line(rec), file=out, flush=True)

    def on_status(status: LinkStatus) -> None:
        if args.json:
            emit_json({"event": "link", **{k: v for k, v in status_json(status).items() if k in _LINK_FIELDS}}, out)
        else:
            detail = status.refused_reason or status.mode or ""
            if status.mode == "conn-fallback" and status.fallback_reason:
                detail += f" ({status.fallback_reason})"
            print(f"link {status.state}{'  ' + detail if detail else ''}", file=sys.stderr, flush=True)

    stop = stop or asyncio.Event()
    loop = asyncio.get_running_loop()
    handled = []
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError, RuntimeError, ValueError):
            loop.add_signal_handler(sig, stop.set)
            handled.append(sig)

    link_cfg = {
        "id": args.host,
        "kind": "client",
        "host": args.host,
        "port": args.port,
        "module": module,
        "lstn_fallback": getattr(args, "lstn_fallback", True),
    }
    runtime = LinkRuntime(
        link_cfg,
        config,
        store,
        EventHub(),
        derive=make_derive(decoders) if decoders else None,
        on_recording=on_recording,
        on_status=on_status,
    )
    try:
        await runtime.start()
    except DaemonError as exc:
        raise CliError(str(exc)) from None
    refused = None
    try:
        while not stop.is_set():
            status = runtime.link.status() if runtime.link is not None else None
            if status is not None and status.state == LinkState.REFUSED:
                refused = status.refused_reason
                break
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), POLL_S)
    finally:
        await runtime.stop()
        for sig in handled:
            loop.remove_signal_handler(sig)
    if refused is not None:
        print(f"m17bench: {refused}", file=sys.stderr)
        return EXIT_ERROR
    return EXIT_OK
