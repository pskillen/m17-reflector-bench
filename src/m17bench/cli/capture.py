"""``m17bench capture``: link listen-only to one reflector module and record every stream, in the foreground."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import signal
import sys
import time
from typing import TextIO

from m17bench.cli._common import EXIT_ERROR, EXIT_OK, CliError, add_data_arg, config_of, data_dir_of, emit_json, error
from m17bench.codec import available, make_derive
from m17bench.links.base import LinkState, LinkStatus
from m17bench.links.client import CallsignError, ClientLink, link_callsign
from m17bench.protocol.packets import StreamPacket, classify
from m17bench.store.recordings import Recording, RecordingStore
from m17bench.streams.assembler import Arrival, Assembler, Stream

TICK_S = 0.2


def register(subparsers: argparse._SubParsersAction) -> None:
    p = subparsers.add_parser("capture", help="link to a reflector module (listen-only) and record its streams")
    p.add_argument("--host", required=True, help="reflector host name or address")
    p.add_argument("--port", type=int, default=17000)
    p.add_argument("--module", required=True, help="module letter A-Z")
    p.add_argument("--callsign", help="your callsign (default: operator_callsign in config)")
    p.add_argument("--suffix", help="the one-letter link suffix (default: link_suffix in config, else B)")
    add_data_arg(p)
    p.add_argument("--only-sources", metavar="CALL,...", help="keep only streams from these source callsigns")
    p.add_argument("--json", action="store_true", help="one NDJSON object per event")
    p.set_defaults(func=cmd_capture)


def cmd_capture(args: argparse.Namespace) -> int:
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
        callsign = link_callsign(operator, args.suffix or config.link_suffix)
    except CallsignError as exc:
        raise CliError(str(exc)) from None
    module = args.module.upper()
    if len(module) != 1 or not "A" <= module <= "Z":
        raise CliError(f"a module is one letter A-Z, got {args.module!r}")
    if args.only_sources is not None:
        only = {s.strip().upper() for s in args.only_sources.split(",") if s.strip()}
    else:
        only = {str(s).upper() for s in config.capture.get("only_sources", [])}
    own = operator.strip().upper()

    store = RecordingStore(data_dir_of(args, config))
    decoders = available(config)
    if not decoders:
        print("m17bench: no decoder found; recordings will have no WAV (see `m17bench decoders`)", file=sys.stderr)
    derive = make_derive(decoders) if decoders else None
    link_id = args.host
    assembler = Assembler(link_id)

    def keep(streams: list[Stream]) -> None:
        for stream in streams:
            src = stream.packets[0].packet.lsd.src_call
            if only and src not in only:
                continue
            rec = store.write(stream, link=link_id, module=module, self_=src == own, derive=derive)
            if args.json:
                emit_json({"event": "recording", "report": rec.report}, out)
            else:
                print(recording_line(rec), file=out, flush=True)

    def on_datagram(data: bytes, peer: tuple[str, int], t_mono_ns: int, t_utc_ns: int) -> None:
        packet = classify(data)
        if isinstance(packet, StreamPacket):
            keep(assembler.feed(Arrival(data, peer, t_mono_ns, t_utc_ns), packet).closed)

    def on_status(status: LinkStatus) -> None:
        if args.json:
            emit_json(
                {
                    "event": "link",
                    "state": str(status.state),
                    "mode": status.mode,
                    "host": status.host,
                    "port": status.port,
                    "module": status.module,
                    "callsign": status.callsign,
                    "designation": status.designation,
                    "relinks": status.relinks,
                    "refused_reason": status.refused_reason,
                },
                out,
            )
        else:
            detail = status.refused_reason or status.mode or ""
            print(f"link {status.state}{'  ' + detail if detail else ''}", file=sys.stderr, flush=True)

    stop = stop or asyncio.Event()
    loop = asyncio.get_running_loop()
    handled = []
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError, RuntimeError, ValueError):
            loop.add_signal_handler(sig, stop.set)
            handled.append(sig)

    link = ClientLink(
        id=link_id,
        host=args.host,
        port=args.port,
        module=module,
        callsign=callsign,
        on_datagram=on_datagram,
        on_status=on_status,
    )
    await link.start()
    refused = None
    try:
        while not stop.is_set():
            if link.status().state == LinkState.REFUSED:
                refused = link.status().refused_reason
                break
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), TICK_S)
            keep(assembler.tick(time.monotonic_ns()))
    finally:
        keep(assembler.flush())
        await link.stop()
        for sig in handled:
            loop.remove_signal_handler(sig)
    if refused is not None:
        print(f"m17bench: {refused}", file=sys.stderr)
        return EXIT_ERROR
    return EXIT_OK
