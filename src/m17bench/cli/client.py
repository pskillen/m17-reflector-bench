"""Commands that control the running daemon through its API: ``status``, ``link``, ``capture on|off``, ``wait`` and
``watch``. With no daemon they exit 2 and say how to start one.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections.abc import Callable
from typing import TextIO

from m17bench.cli._common import EXIT_NEGATIVE, EXIT_OK, CliError, add_data_arg, data_dir_of, emit_json, error
from m17bench.cli.apiclient import ApiClient, ApiError, DaemonNotRunning
from m17bench.config import DEFAULT_REFLECTOR_PORT
from m17bench.daemon import EVENT_TYPES


def register(subparsers: argparse._SubParsersAction) -> None:
    p = subparsers.add_parser("status", help="the running daemon: version, links, decoders, recordings")
    add_data_arg(p)
    p.add_argument("--json", action="store_true", help="print the status object")
    p.set_defaults(func=run(cmd_status))

    link = subparsers.add_parser("link", help="add, remove, start and stop the daemon's reflector links")
    sub = link.add_subparsers(dest="link_command", metavar="<subcommand>", required=True)
    p = sub.add_parser("add", help="add a link (saved to the config) and start it")
    p.add_argument("--host", required=True, help="reflector host name or address")
    p.add_argument("--port", type=int, default=DEFAULT_REFLECTOR_PORT)
    p.add_argument("--module", required=True, help="module letter A-Z")
    p.add_argument("--id", help="link id (default: <host>-<module>, lower case)")
    p.add_argument("--no-capture", action="store_true", help="watch the link's streams but do not record them")
    add_data_arg(p)
    p.add_argument("--json", action="store_true", help="print the link object")
    p.set_defaults(func=run(cmd_link_add))
    for name, words in (("rm", "remove a link"), ("up", "start a link"), ("down", "stop a link")):
        p = sub.add_parser(name, help=words)
        p.add_argument("id")
        add_data_arg(p)
        p.add_argument("--json", action="store_true", help='print the link object (rm: {"removed": ID})')
        p.set_defaults(func=run(cmd_link_action), link_action=name)

    p = subparsers.add_parser("wait", help="wait for the next recorded stream and print its report")
    p.add_argument("--stream", action="store_true", required=True, help="wait for a stream (the only kind for now)")
    p.add_argument("--from", dest="src", metavar="CALL", help="only a stream from this source callsign")
    p.add_argument("--link", metavar="ID", help="only a stream on this link")
    p.add_argument("--timeout", type=float, default=60.0, help="seconds to wait (default 60); exit 1 when it passes")
    add_data_arg(p)
    p.add_argument("--json", action="store_true", help="print the report JSON")
    p.set_defaults(func=run(cmd_wait))

    p = subparsers.add_parser("watch", help="print the daemon's events, one JSON object per line, until Ctrl-C")
    p.add_argument("--types", metavar="TYPE,...", help=f"only these event types: {', '.join(sorted(EVENT_TYPES))}")
    add_data_arg(p)
    p.add_argument("--json", action="store_true", help="accepted for symmetry; the output is always NDJSON")
    p.set_defaults(func=run(cmd_watch))


def run(func):
    def wrapper(args: argparse.Namespace) -> int:
        try:
            return func(args)
        except (CliError, ApiError, DaemonNotRunning) as exc:
            return error(str(exc))

    return wrapper


def api_of(args: argparse.Namespace) -> ApiClient:
    """The client for the daemon on this data dir; ``DaemonNotRunning`` when there is none."""
    return ApiClient.from_data_dir(data_dir_of(args))


def maybe_api(args: argparse.Namespace) -> ApiClient | None:
    """The client when a daemon is running on this data dir, else ``None`` (offline commands read the store)."""
    try:
        return api_of(args)
    except DaemonNotRunning:
        return None


# -- words ----------------------------------------------------------------------------------------------------------


def link_line(link: dict) -> str:
    capture = "recording" if link.get("capture") else "not recording"
    extra = f"  error: {link['error']}" if link.get("error") else ""
    streams = len(link.get("active_streams") or [])
    busy = f"  {streams} active stream{'s' if streams != 1 else ''}" if streams else ""
    return (
        f"{link['id']}  {link['host']}:{link['port']} module {link['module']}  {link['state']}  {capture}{busy}{extra}"
    )


# -- commands -------------------------------------------------------------------------------------------------------


def cmd_status(args: argparse.Namespace) -> int:
    status = api_of(args).get("/api/status")
    if args.json:
        emit_json(status)
        return EXIT_OK
    print(f"m17bench {status['version']}  since {status.get('started_utc') or '-'}")
    print(f"  operator {status.get('operator_callsign') or '(not set)'}  recordings {status['recordings']}")
    decoders = [d["name"] for d in status.get("decoders", []) if d.get("found")]
    print(f"  decoders {', '.join(decoders) or 'none found'}")
    if status.get("tx"):
        from m17bench.cli.tx import tx_line

        print("  " + tx_line(status["tx"]))
    if not status["links"]:
        print("  no links: add one with `m17bench link add --host H --module T`")
    for link in status["links"]:
        print("  " + link_line(link))
    return EXIT_OK


def cmd_link_add(args: argparse.Namespace) -> int:
    body = {"host": args.host, "port": args.port, "module": args.module, "capture": not args.no_capture}
    if args.id:
        body["id"] = args.id
    link = api_of(args).post("/api/links", body)
    if args.json:
        emit_json(link)
    else:
        print(link_line(link))
    return EXIT_OK


def cmd_link_action(args: argparse.Namespace) -> int:
    api = api_of(args)
    if args.link_action == "rm":
        api.delete(f"/api/links/{args.id}")
        if args.json:
            emit_json({"removed": args.id})
        else:
            print(f"removed {args.id}")
        return EXIT_OK
    link = api.post(f"/api/links/{args.id}/{args.link_action}")
    if args.json:
        emit_json(link)
    else:
        print(link_line(link))
    return EXIT_OK


def cmd_capture_toggle(args: argparse.Namespace) -> int:
    """``capture on|off [--link ID]``: turn recording on or off for one link, or every link."""
    api = api_of(args)
    on = args.toggle == "on"
    ids = [args.link] if args.link else [link["id"] for link in api.get("/api/links")]
    if not ids:
        raise CliError("the daemon has no links: add one with `m17bench link add`")
    for link_id in ids:
        link = api.put(f"/api/links/{link_id}/capture", {"on": on})
        if args.json:
            emit_json(link)
        else:
            print(link_line(link))
    return EXIT_OK


def stream_matches(event: dict, *, src: str | None = None, link: str | None = None) -> bool:
    """True for a ``stream_close`` event of a recorded stream that passes the filters (callsigns ignore case)."""
    if event.get("type") != "stream_close" or not event.get("recorded"):
        return False
    if src is not None and (event.get("src") or "").upper() != src.strip().upper():
        return False
    return link is None or event.get("link") == link


def wait_for_event(
    api: ApiClient,
    *,
    types: set[str],
    match: Callable[[dict], bool],
    timeout: float = 60.0,
    on_subscribed: Callable[[], None] | None = None,
) -> dict | None:
    """The first event of ``types`` for which ``match`` is true within ``timeout`` seconds, else ``None``.

    The subscription is open before ``on_subscribed`` is called, so an event caused after that is not missed.
    """
    deadline = time.monotonic() + timeout
    try:
        for event in api.events(types, read_timeout=max(timeout, 0.01), on_subscribed=on_subscribed):
            if match(event):
                return event
            if time.monotonic() >= deadline:
                return None
    except TimeoutError:
        return None
    return None


def wait_for_stream(
    api: ApiClient,
    *,
    src: str | None = None,
    link: str | None = None,
    timeout: float = 60.0,
    on_subscribed: Callable[[], None] | None = None,
) -> dict | None:
    """The first matching ``stream_close`` event (see ``stream_matches``) within ``timeout`` seconds, else ``None``."""
    return wait_for_event(
        api,
        types={"stream_close"},
        match=lambda event: stream_matches(event, src=src, link=link),
        timeout=timeout,
        on_subscribed=on_subscribed,
    )


def cmd_wait(args: argparse.Namespace) -> int:
    from m17bench.cli.offline import report_in_words

    api = api_of(args)
    event = wait_for_stream(api, src=args.src, link=args.link, timeout=args.timeout)
    if event is None:
        print(f"m17bench: no matching stream in {args.timeout:g} s", file=sys.stderr)
        return EXIT_NEGATIVE
    report = api.get(f"/api/recordings/{event['id']}/report")
    if args.json:
        emit_json(report)
    else:
        print(report_in_words(report))
    return EXIT_OK


def cmd_watch(args: argparse.Namespace, *, out: TextIO | None = None) -> int:
    out = out or sys.stdout
    types = {t.strip() for t in args.types.split(",") if t.strip()} if args.types else None
    api = api_of(args)
    try:
        for event in api.events(types):
            out.write(json.dumps(event) + "\n")
            out.flush()
    except KeyboardInterrupt:
        pass
    return EXIT_OK
