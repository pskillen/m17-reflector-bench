"""``report``, ``recordings ls|show|report|files|label|rm|prune`` and ``import``.

The recordings commands go through the daemon's API when one is running on the data dir (so it announces changes),
and read the store directly when none is. ``import`` always writes the store directly.
"""

from __future__ import annotations

import argparse
import json
import shutil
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
from m17bench.cli.apiclient import ApiClient, ApiError, DaemonNotRunning
from m17bench.codec import available, make_derive
from m17bench.store.importers import M17sImportError, import_m17s
from m17bench.store.recordings import CARD, REPORT, RecordingStore

PAGE = 500  # the API's largest page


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

    p = sub.add_parser("report", help="the report of one recording (exit 1 when it is not whole)")
    p.add_argument("id")
    add_data_arg(p)
    p.add_argument("--json", action="store_true", help="print the report JSON")
    p.set_defaults(func=_run(cmd_recording_report))

    p = sub.add_parser("files", help="list a recording's files, or download one with --get")
    p.add_argument("id")
    p.add_argument("--get", metavar="NAME", help="copy this file out of the recording")
    p.add_argument("-o", "--output", metavar="PATH", help="where --get writes (default: NAME in the current folder)")
    add_data_arg(p)
    p.add_argument("--json", action="store_true", help='print {"id": ..., "files": [...]}')
    p.set_defaults(func=_run(cmd_files))

    p = sub.add_parser("prune", help="delete old recordings by capture.retention_days and capture.max_gb")
    p.add_argument("--dry-run", action="store_true", help="say what would go; delete nothing")
    add_data_arg(p)
    p.add_argument("--json", action="store_true", help='print {"removed": [...], "dry_run": ...}')
    p.set_defaults(func=_run(cmd_prune))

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
        except (CliError, ApiError, DaemonNotRunning) as exc:
            return error(str(exc))

    return wrapper


def _store(args: argparse.Namespace) -> RecordingStore:
    return RecordingStore(data_dir_of(args))


def _api(args: argparse.Namespace) -> ApiClient | None:
    """The daemon's client when one is running on the data dir, else ``None``."""
    try:
        return ApiClient.from_data_dir(data_dir_of(args))
    except DaemonNotRunning:
        return None


def _api_list(api: ApiClient, **filters) -> list[dict]:
    cards: list[dict] = []
    while True:
        page = api.get("/api/recordings", **filters, limit=PAGE, offset=len(cards))
        cards.extend(page["recordings"])
        if not page["recordings"] or len(cards) >= page["total"]:
            return cards


def _api_get(api: ApiClient, rec_id: str, suffix: str = "") -> dict:
    try:
        return api.get(f"/api/recordings/{rec_id}{suffix}")
    except ApiError as exc:
        if exc.status == 404:
            raise CliError(f"no recording {rec_id!r} on the running daemon") from None
        raise


def file_names(report: dict) -> list[str]:
    """The files a recording's report names, then the report and card: what ``recordings files`` lists."""
    files = report.get("files") or {}
    names = [files.get("packets"), files.get("c2"), *sorted((files.get("wav") or {}).values()), REPORT, CARD]
    out: list[str] = []
    for name in names:
        if isinstance(name, str) and name and name not in out:
            out.append(name)
    return out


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


def _report_of(args: argparse.Namespace, rec_id: str) -> dict:
    api = _api(args)
    if api is not None:
        return _api_get(api, rec_id, "/report")
    return _get(_store(args), rec_id).report


def _print_report(args: argparse.Namespace, report: dict) -> int:
    if args.json:
        emit_json(report)
    else:
        print(report_in_words(report))
    return EXIT_OK if report["verdict"]["whole"] else EXIT_NEGATIVE


def cmd_recording_report(args: argparse.Namespace) -> int:
    return _print_report(args, _report_of(args, args.id))


def cmd_report(args: argparse.Namespace) -> int:
    target = Path(args.target).expanduser()
    if target.is_dir():
        path = target / REPORT
        if not path.is_file():
            raise CliError(f"{target} is not a recording folder (no {REPORT})")
        report = json.loads(path.read_text(encoding="utf-8"))
    else:
        report = _report_of(args, args.target)
    return _print_report(args, report)


def cmd_ls(args: argparse.Namespace) -> int:
    issues = True if args.issues else None
    api = _api(args)
    if api is not None:
        cards = _api_list(api, since=args.since, src=args.src, issues=issues)
    else:
        store = _store(args)
        cards = [store.with_counts(c) for c in store.list(since=args.since, src=args.src, issues=issues)]
    for card in cards:
        if args.json:
            emit_json(card)
        else:
            print(_summary(card))
    return EXIT_OK


def cmd_show(args: argparse.Namespace) -> int:
    api = _api(args)
    if api is not None:
        both = _api_get(api, args.id)
        card, report, folder = both["card"], both["report"], None
    else:
        rec = _get(_store(args), args.id)
        card, report, folder = rec.card, rec.report, rec.path
    if args.json:
        emit_json({"card": card, "report": report})
        return EXIT_OK
    print(_summary(card))
    c = card
    if folder is not None:
        print(f"  folder {folder}")
    print(f"  timing {c.get('timing')}  self {c.get('self')}  imported from {c.get('imported_from') or '-'}")
    if c.get("notes"):
        print(f"  notes: {c['notes']}")
    if c.get("tags"):
        print(f"  tags: {', '.join(c['tags'])}")
    print(report_in_words(report))
    return EXIT_OK


def cmd_files(args: argparse.Namespace) -> int:
    api = _api(args)
    if api is not None:
        names = file_names(_api_get(api, args.id, "/report"))
        folder = None
    else:
        rec = _get(_store(args), args.id)
        names, folder = file_names(rec.report), rec.path
        names = [n for n in names if (folder / n).is_file()]
    if args.get is None:
        if args.output:
            raise CliError("-o goes with --get")
        if args.json:
            emit_json({"id": args.id, "files": names})
        else:
            print("\n".join(names))
        return EXIT_OK
    if args.get not in names:
        raise CliError(f"recording {args.id} has no file {args.get!r}; it has {', '.join(names)}")
    out = Path(args.output or args.get).expanduser()
    if api is not None:
        try:
            out.write_bytes(api.download(f"/api/recordings/{args.id}/files/{args.get}"))
        except ApiError as exc:
            if exc.status == 404:
                raise CliError(f"recording {args.id} has no file {args.get!r}") from None
            raise
    else:
        assert folder is not None
        shutil.copyfile(folder / args.get, out)
    if args.json:
        emit_json({"id": args.id, "file": args.get, "path": str(out)})
    else:
        print(f"wrote {out}")
    return EXIT_OK


def cmd_prune(args: argparse.Namespace) -> int:
    api = _api(args)
    if api is not None:
        result = api.post("/api/recordings/prune", {"dry_run": args.dry_run})
    else:
        config = config_of(args)
        days, max_gb = config.capture.get("retention_days"), config.capture.get("max_gb")
        if days is None and max_gb is None:
            print("m17bench: no retention limit is set (capture.retention_days, capture.max_gb)", file=sys.stderr)
        removed = RecordingStore(data_dir_of(args, config)).prune(
            retention_days=days, max_gb=max_gb, dry_run=args.dry_run
        )
        result = {"removed": removed, "dry_run": args.dry_run}
    if args.json:
        emit_json(result)
    else:
        verb = "would remove" if result["dry_run"] else "removed"
        for rec_id in result["removed"]:
            print(f"{verb} {rec_id}")
        if not result["removed"]:
            print("nothing to prune")
    return EXIT_OK


def cmd_label(args: argparse.Namespace) -> int:
    api = _api(args)
    if api is not None:
        _api_get(api, args.id)
        body = {k: v for k, v in (("label", args.label), ("notes", args.notes), ("tags", args.tag)) if v is not None}
        card = api.patch(f"/api/recordings/{args.id}", body)
        if args.json:
            emit_json(card)
        else:
            print(_summary(card))
        return EXIT_OK
    store = _store(args)
    _get(store, args.id)
    card = store.label(args.id, label=args.label, notes=args.notes, tags=args.tag)
    if args.json:
        emit_json(card)
    else:
        print(_summary(card))
    return EXIT_OK


def cmd_rm(args: argparse.Namespace) -> int:
    api = _api(args)
    if api is not None:
        _api_get(api, args.id)
        if not args.yes:
            raise CliError(f"add --yes to delete {args.id}")
        api.delete(f"/api/recordings/{args.id}")
        print(f"removed {args.id}")
        return EXIT_OK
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
