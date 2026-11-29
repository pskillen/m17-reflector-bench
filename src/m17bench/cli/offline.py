"""Offline commands that read the store directly: ``report``, ``recordings ls|show|label|rm`` and ``import``."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from m17bench.cli._common import (
    EXIT_NEGATIVE,
    EXIT_OK,
    CliError,
    add_data_arg,
    config_of,
    data_dir_of,
    emit_json,
    error,
)
from m17bench.codec import available, make_derive
from m17bench.store.importers import M17sImportError, import_m17s
from m17bench.store.recordings import REPORT, RecordingStore


def register(subparsers: argparse._SubParsersAction) -> None:
    p = subparsers.add_parser("report", help="show the report of one recording (exit 1 when it is not whole)")
    p.add_argument("target", metavar="ID|DIR", help="a recording id, or a recording folder")
    add_data_arg(p)
    p.add_argument("--json", action="store_true", help="print the report JSON")
    p.set_defaults(func=_run(cmd_report))

    rec = subparsers.add_parser("recordings", help="list, show, label and remove recordings")
    sub = rec.add_subparsers(dest="recordings_command", metavar="<subcommand>", required=True)

    p = sub.add_parser("ls", help="list recordings, newest first")
    p.add_argument(
        "--since", metavar="UTC", help="started at or after this ISO time, e.g. 2026-11-29 or 2026-11-29T15:00"
    )
    p.add_argument("--src", metavar="CALL", help="only this source callsign")
    p.add_argument("--issues", action="store_true", help="only recordings that are not whole")
    add_data_arg(p)
    p.add_argument("--json", action="store_true", help="one card per line")
    p.set_defaults(func=_run(cmd_ls))

    p = sub.add_parser("show", help="the card and report of one recording")
    p.add_argument("id")
    add_data_arg(p)
    p.add_argument("--json", action="store_true", help='print {"card": ..., "report": ...}')
    p.set_defaults(func=_run(cmd_show))

    p = sub.add_parser("label", help="set a recording's label, notes or tags")
    p.add_argument("id")
    p.add_argument("--label")
    p.add_argument("--notes")
    p.add_argument("--tag", action="append", metavar="TAG", help="a tag; repeat for more (replaces the tags)")
    add_data_arg(p)
    p.add_argument("--json", action="store_true", help="print the new card")
    p.set_defaults(func=_run(cmd_label))

    p = sub.add_parser("rm", help="delete a recording")
    p.add_argument("id")
    p.add_argument("--yes", action="store_true", help="really delete it")
    add_data_arg(p)
    p.set_defaults(func=_run(cmd_rm))

    p = subparsers.add_parser("import", help="import older .m17s capture files")
    p.add_argument("source", metavar="FILE|DIR", help="an .m17s file, or a directory of them")
    p.add_argument("--module", help="the module letter the capture came from")
    add_data_arg(p)
    p.add_argument("--json", action="store_true", help="one NDJSON object per recording")
    p.set_defaults(func=_run(cmd_import))


def _run(func):
    def wrapper(args: argparse.Namespace) -> int:
        try:
            return func(args)
        except CliError as exc:
            return error(str(exc))

    return wrapper


def _store(args: argparse.Namespace) -> RecordingStore:
    return RecordingStore(data_dir_of(args))


def _get(store: RecordingStore, id: str):
    try:
        return store.get(id)
    except KeyError:
        raise CliError(f"no recording {id!r} in {store.root}") from None


def _summary(card: dict) -> str:
    state = "whole" if card.get("whole") else "not whole"
    label = f"  [{card['label']}]" if card.get("label") else ""
    return f"{card['id']}  {card.get('src')} → {card.get('dst')}  {card.get('frames')} frames  {state}{label}"


def report_in_words(report: dict) -> str:
    f = report["frames"]
    lines = [
        f"{report.get('id', '(no id)')}",
        (
            f"  {report['src']} → {report['dst']}  module {report.get('module') or '-'}  link {report['link']}"
            f"  sid {report['sid']}"
        ),
        f"  started {report['started_utc']}  {report['duration_s']} s  ended by {report['ended_by']}",
        (
            f"  {report['packets']} packets; frames {f['first_fn']}..{f['last_fn']}: {f['ok']} of {f['expected']} ok,"
            f" {f['repeats']} repeats, {f['trailer']} trailer, {f['crc_fail']} CRC failures"
        ),
    ]
    meta = report.get("meta") or {}
    if meta.get("kind") == "text" and meta.get("text"):
        lines.append(f"  text: {meta['text']}")
    timing = report.get("timing")
    if timing is None:
        lines.append("  timing: none (no arrival times)")
    else:
        ia = timing["interarrival_ms"]
        lines.append(
            f"  timing: mean {ia['mean']} ms, p95 {ia['p95']} ms, max {ia['max']} ms, {timing['late_frames']} late"
        )
    verdict = report["verdict"]
    lines.append("  verdict: whole" if verdict["whole"] else "  verdict: not whole")
    lines.extend(f"    - {reason}" for reason in verdict["reasons"])
    return "\n".join(lines)


def cmd_report(args: argparse.Namespace) -> int:
    target = Path(args.target).expanduser()
    if target.is_dir():
        path = target / REPORT
        if not path.is_file():
            raise CliError(f"{target} is not a recording folder (no {REPORT})")
        report = json.loads(path.read_text(encoding="utf-8"))
    else:
        report = _get(_store(args), args.target).report
    if args.json:
        emit_json(report)
    else:
        print(report_in_words(report))
    return EXIT_OK if report["verdict"]["whole"] else EXIT_NEGATIVE


def cmd_ls(args: argparse.Namespace) -> int:
    cards = _store(args).list(since=args.since, src=args.src, issues=True if args.issues else None)
    for card in cards:
        if args.json:
            emit_json(card)
        else:
            print(_summary(card))
    return EXIT_OK


def cmd_show(args: argparse.Namespace) -> int:
    rec = _get(_store(args), args.id)
    if args.json:
        emit_json({"card": rec.card, "report": rec.report})
        return EXIT_OK
    print(_summary(rec.card))
    c = rec.card
    print(f"  folder {rec.path}")
    print(f"  timing {c['timing']}  self {c['self']}  imported from {c['imported_from'] or '-'}")
    if c.get("notes"):
        print(f"  notes: {c['notes']}")
    if c.get("tags"):
        print(f"  tags: {', '.join(c['tags'])}")
    print(report_in_words(rec.report))
    return EXIT_OK


def cmd_label(args: argparse.Namespace) -> int:
    store = _store(args)
    _get(store, args.id)
    card = store.label(args.id, label=args.label, notes=args.notes, tags=args.tag)
    if args.json:
        emit_json(card)
    else:
        print(_summary(card))
    return EXIT_OK


def cmd_rm(args: argparse.Namespace) -> int:
    store = _store(args)
    _get(store, args.id)
    if not args.yes:
        raise CliError(f"add --yes to delete {args.id}")
    store.remove(args.id)
    print(f"removed {args.id}")
    return EXIT_OK


def cmd_import(args: argparse.Namespace) -> int:
    source = Path(args.source).expanduser()
    if not source.exists():
        raise CliError(f"{source} does not exist")
    module = args.module.upper() if args.module else None
    if module is not None and (len(module) != 1 or not "A" <= module <= "Z"):
        raise CliError(f"a module is one letter A-Z, got {args.module!r}")
    config = config_of(args)
    decoders = available(config)
    derive = make_derive(decoders) if decoders else None
    try:
        recordings = import_m17s(source, RecordingStore(data_dir_of(args, config)), module=module, derive=derive)
    except (M17sImportError, OSError) as exc:
        raise CliError(str(exc)) from None
    for rec in recordings:
        bad = rec.report.get("import", {}).get("bad_lines", 0)
        if args.json:
            emit_json({"event": "recording", "report": rec.report})
        else:
            print(_summary(rec.card) + (f"  ({bad} bad lines skipped)" if bad else ""))
    if not recordings:
        print(f"no .m17s files in {source}", file=sys.stderr)
    return EXIT_OK
