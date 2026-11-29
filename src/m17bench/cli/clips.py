"""Clip commands: ``clip add``, ``clip ls`` and ``clip preview``. Offline on ``<data>/clips``; nothing is sent."""

from __future__ import annotations

import argparse
from pathlib import Path

from m17bench.cli._common import EXIT_OK, CliError, add_data_arg, config_of, data_dir_of, emit_json, error
from m17bench.codec import CodecError, available, encoders, write_wav
from m17bench.codec.base import FRAME_BYTES
from m17bench.store import ClipError, ClipStore, RecordingStore
from m17bench.store.clips import GAPS


def register(subparsers: argparse._SubParsersAction) -> None:
    clip = subparsers.add_parser("clip", help="make, list and preview clips (what the bench can send)")
    sub = clip.add_subparsers(dest="clip_command", metavar="<subcommand>", required=True)

    p = sub.add_parser("add", help="store a clip from a .wav, .c2 or .bin file, or a recording")
    p.add_argument("source", metavar="FILE|rec:ID", help="a .wav, .c2 or .bin file, or rec:<recording id>")
    p.add_argument("--gaps", choices=GAPS, default="skip", help="for a recording: leave missing frames out or silent")
    p.add_argument("--no-normalise", action="store_true", help="for a WAV: keep its level (default: peak at -3 dBFS)")
    add_data_arg(p)
    p.add_argument("--json", action="store_true", help="print the clip card")
    p.set_defaults(func=_run(cmd_add))

    p = sub.add_parser("ls", help="list the clips, built-ins first")
    add_data_arg(p)
    p.add_argument("--json", action="store_true", help="one clip card per line")
    p.set_defaults(func=_run(cmd_ls))

    p = sub.add_parser("preview", help="decode a clip to a WAV, to hear what would go out")
    p.add_argument("clip", metavar="ID|builtin:NAME", help="a clip id (or 8+ digit prefix) or builtin:NAME")
    p.add_argument("-o", "--output", metavar="OUT.wav", help="default <name>.<decoder>.wav in the current folder")
    p.add_argument("--decoder", metavar="NAME", help="c2fx or libcodec2 (default: the first one found)")
    add_data_arg(p)
    p.set_defaults(func=_run(cmd_preview))


def _run(func):
    def wrapper(args: argparse.Namespace) -> int:
        try:
            return func(args)
        except (CliError, ClipError) as exc:
            return error(str(exc))

    return wrapper


def _line(card: dict) -> str:
    return f"{card['id'][:12]}  {card['kind']:<9}  {card['duration_s']:6.2f} s  {card['name']}"


def cmd_add(args: argparse.Namespace) -> int:
    config = config_of(args)
    data = data_dir_of(args, config)
    store = ClipStore(data)
    if args.source.startswith("rec:"):
        clip = store.add_recording(args.source.removeprefix("rec:"), RecordingStore(data), gaps=args.gaps)
    else:
        path = Path(args.source).expanduser()
        encoder = None
        if path.suffix.lower() == ".wav":
            found = encoders(config)
            encoder = found[0] if found else None
        clip = store.add_file(path, encoder=encoder, normalise=not args.no_normalise)
    if args.json:
        emit_json(clip.card)
    else:
        print(f"{clip.id}  {clip.card['frames']} frames  {clip.card['duration_s']:.2f} s  {clip.card['name']}")
    return EXIT_OK


def cmd_ls(args: argparse.Namespace) -> int:
    for card in ClipStore(data_dir_of(args)).list():
        if args.json:
            emit_json(card)
        else:
            print(_line(card))
    return EXIT_OK


def cmd_preview(args: argparse.Namespace) -> int:
    config = config_of(args)
    data = data_dir_of(args, config)
    clip = ClipStore(data).resolve(args.clip, RecordingStore(data))
    decoders = available(config)
    if args.decoder:
        decoders = [d for d in decoders if d.name == args.decoder]
        if not decoders:
            raise CliError(f"decoder {args.decoder!r} not found (see `m17bench decoders`)")
    if not decoders:
        raise CliError("no decoder found (see `m17bench decoders`)")
    decoder = decoders[0]
    frames = [half for p in clip.payloads for half in (p[:FRAME_BYTES], p[FRAME_BYTES:])]
    try:
        pcm = decoder.decode_frames(frames)
    except CodecError as exc:
        raise CliError(str(exc)) from None
    out = Path(args.output).expanduser() if args.output else Path(f"{clip.card['name']}.{decoder.name}.wav")
    write_wav(out, pcm)
    print(f"{out}  {len(pcm) // 2 / 8000:.2f} s  {decoder.name} {decoder.version}")
    return EXIT_OK
