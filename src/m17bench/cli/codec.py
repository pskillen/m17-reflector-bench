"""Codec commands: ``decoders``, ``decode``, ``compare`` and ``reanalyse``."""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
from pathlib import Path

from m17bench.cli._common import (
    EXIT_ERROR,
    EXIT_NEGATIVE,
    EXIT_OK,
    CliError,
    add_data_arg,
    config_of,
    data_dir_of,
    emit_json,
    error,
)
from m17bench.codec import CodecError, available, describe, make_derive, write_wav
from m17bench.codec.base import FRAME_BYTES
from m17bench.store.importers import M17sImportError, read_m17s
from m17bench.store.recordings import RecordingStore, load_stream
from m17bench.streams.analysis import IN_SEQUENCE, classify_packets, codec_frames
from m17bench.streams.assembler import Stream
from m17bench.streams.compare import compare

PAYLOAD_BYTES = 2 * FRAME_BYTES
C2_HEADER = bytes.fromhex("c0dec201020000")  # the optional header c2fx_dec skips


def register(subparsers: argparse._SubParsersAction) -> None:
    p = subparsers.add_parser("decoders", help="list the voice decoders this machine has")
    p.add_argument("--json", action="store_true", help="one object per decoder")
    p.set_defaults(func=_run(cmd_decoders))

    p = subparsers.add_parser("decode", help="decode a recording or a codec file to a WAV")
    p.add_argument("target", metavar="ID|DIR|FILE", help="a recording id or folder, an .m17s, a .c2 or a .bin file")
    p.add_argument("--decoder", metavar="NAME", help="c2fx or libcodec2 (default: the first one found)")
    p.add_argument("-o", "--output", metavar="OUT.wav", help="default <name>.<decoder>.wav in the current folder")
    add_data_arg(p)
    p.set_defaults(func=_run(cmd_decode))

    p = subparsers.add_parser("compare", help="compare two streams frame by frame (exit 1 when they differ)")
    p.add_argument("a", metavar="A", help="a recording id or folder, an .m17s, a .c2 or a .bin file")
    p.add_argument("b", metavar="B")
    p.add_argument("--align", choices=("fn", "auto"), default="fn", help="pair by frame number, or find the offset")
    p.add_argument("--include-trailers", action="store_true", help="append trailer frames after the last slot")
    add_data_arg(p)
    p.add_argument("--json", action="store_true", help="print the compare result")
    p.set_defaults(func=_run(cmd_compare))

    p = subparsers.add_parser("reanalyse", help="rebuild reports and WAVs from the stored packets")
    which = p.add_mutually_exclusive_group(required=True)
    which.add_argument("id", nargs="?", help="a recording id")
    which.add_argument("--all", action="store_true", help="every recording")
    add_data_arg(p)
    p.add_argument("--json", action="store_true", help="one recording event per line")
    p.set_defaults(func=_run(cmd_reanalyse))


def _run(func):
    def wrapper(args: argparse.Namespace) -> int:
        try:
            return func(args)
        except CliError as exc:
            return error(str(exc))

    return wrapper


# -- sides ------------------------------------------------------------------------------------------------------------


@dataclass
class Side:
    """What a command argument names: a stream (recordings, ``.m17s``) or bare codec frames (``.c2``, ``.bin``)."""

    name: str
    stream: Stream | None = None
    frames: list[bytes] | None = None  # 8-byte codec frames

    def codec_frames(self) -> list[bytes | None]:
        return codec_frames(self.stream) if self.stream is not None else list(self.frames or [])

    def payloads(self, *, include_trailers: bool = False) -> list[tuple[int, bytes]]:
        if self.stream is None:
            frames = self.frames or []
            if len(frames) % 2:
                raise CliError(f"{self.name}: an odd number of codec frames cannot pair into stream payloads")
            return [(i // 2, frames[i] + frames[i + 1]) for i in range(0, len(frames), 2)]
        pairs: list[tuple[int, bytes]] = []
        trailers: list[bytes] = []
        for pc in classify_packets(self.stream):
            payload = self.stream.packets[pc.index].packet.payload
            if pc.cls in IN_SEQUENCE:
                pairs.append((pc.slot, payload))
            elif pc.cls == "trailer" and include_trailers:
                trailers.append(payload)
        last = max((slot for slot, _ in pairs), default=-1)
        pairs.extend((last + 1 + i, payload) for i, payload in enumerate(trailers))
        return pairs


def _split(data: bytes, size: int, name: str) -> list[bytes]:
    if len(data) % size:
        raise CliError(f"{name}: {len(data)} bytes is not a whole number of {size}-byte frames")
    return [data[i : i + size] for i in range(0, len(data), size)]


def load_side(target: str, store: RecordingStore) -> Side:
    path = Path(target).expanduser()
    try:
        if path.is_dir():
            return Side(path.name, stream=load_stream(path))
        if path.is_file():
            suffix = path.suffix.lower()
            if suffix == ".m17s":
                return Side(path.stem, stream=read_m17s(path)[0])
            if suffix == ".c2":
                data = path.read_bytes()
                data = data.removeprefix(C2_HEADER)
                return Side(path.stem, frames=_split(data, FRAME_BYTES, path.name))
            if suffix == ".bin":
                payloads = _split(path.read_bytes(), PAYLOAD_BYTES, path.name)
                return Side(path.stem, frames=[half for p in payloads for half in (p[:FRAME_BYTES], p[FRAME_BYTES:])])
            raise CliError(f"{path.name}: expected a recording folder, an .m17s, a .c2 or a .bin file")
    except (OSError, ValueError, KeyError, M17sImportError) as exc:
        raise CliError(f"{target}: {exc}") from None
    try:
        folder = store.path_of(target)
    except KeyError:
        raise CliError(f"{target} is not a file, a folder or a recording id in {store.root}") from None
    return Side(target, stream=load_stream(folder))


# -- commands ---------------------------------------------------------------------------------------------------------


def cmd_decoders(args: argparse.Namespace) -> int:
    for entry in describe(config_of(args)):
        if args.json:
            emit_json(entry)
        elif entry["found"]:
            print(f"{entry['name']:<10} found      {entry['version']}  {entry['path']}")
        else:
            print(f"{entry['name']:<10} not found  {entry['why_not']}")
    return EXIT_OK


def cmd_decode(args: argparse.Namespace) -> int:
    config = config_of(args)
    decoders = available(config)
    if args.decoder:
        decoders = [d for d in decoders if d.name == args.decoder]
        if not decoders:
            raise CliError(f"decoder {args.decoder!r} not found (see `m17bench decoders`)")
    if not decoders:
        raise CliError("no decoder found (see `m17bench decoders`)")
    decoder = decoders[0]
    side = load_side(args.target, RecordingStore(data_dir_of(args, config)))
    try:
        pcm = decoder.decode_frames(side.codec_frames())
    except CodecError as exc:
        raise CliError(str(exc)) from None
    out = Path(args.output).expanduser() if args.output else Path(f"{side.name}.{decoder.name}.wav")
    write_wav(out, pcm)
    print(f"{out}  {len(pcm) // 2 / 8000:.2f} s  {decoder.name} {decoder.version}")
    return EXIT_OK


def cmd_compare(args: argparse.Namespace) -> int:
    store = RecordingStore(data_dir_of(args))
    a = load_side(args.a, store).payloads(include_trailers=args.include_trailers)
    b = load_side(args.b, store).payloads(include_trailers=args.include_trailers)
    result = compare(a, b, align=args.align)
    if args.json:
        emit_json(result)
    else:
        state = "whole" if result["whole"] else "differ"
        print(
            f"{state}: {result['matched']} of {result['expected']} frames equal, {result['bit_errors']} bit errors,"
            f" offset {result['offset']}, first mismatch {result['first_mismatch']}"
        )
    return EXIT_OK if result["whole"] else EXIT_NEGATIVE


def cmd_reanalyse(args: argparse.Namespace) -> int:
    config = config_of(args)
    store = RecordingStore(data_dir_of(args, config))
    decoders = available(config)
    derive = make_derive(decoders) if decoders else None
    if not decoders:
        print("m17bench: no decoder found; recordings will have no WAV (see `m17bench decoders`)", file=sys.stderr)
    ids = [card["id"] for card in store.list()] if args.all else [args.id]
    failed = 0
    for rec_id in ids:
        try:
            rec = store.reanalyse(rec_id, derive=derive)
        except KeyError:
            raise CliError(f"no recording {rec_id!r} in {store.root}") from None
        except (OSError, ValueError) as exc:
            failed += 1
            print(f"m17bench: {rec_id}: {exc}", file=sys.stderr)
            continue
        if args.json:
            emit_json({"event": "recording", "report": rec.report})
        else:
            state = "whole" if rec.card["whole"] else "not whole"
            print(
                f"{rec_id}  {rec.card['frames']} frames  {state}  wav: {', '.join(rec.report['files']['wav']) or '-'}"
            )
    return EXIT_ERROR if failed else EXIT_OK
