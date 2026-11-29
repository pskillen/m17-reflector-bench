"""The recording store's ``derive`` hook: one ``audio.<decoder>.wav`` per decoder."""

from __future__ import annotations

from pathlib import Path

from m17bench.codec.base import CodecError, Decoder
from m17bench.codec.wavio import write_wav
from m17bench.store.recordings import Derive


def wav_name(decoder: Decoder) -> str:
    return f"audio.{decoder.name}.wav"


def make_derive(decoders: list[Decoder]) -> Derive:
    """A ``Derive`` that decodes the frames with each decoder. A decoder that fails is named in ``decoders`` with its
    ``error`` and writes no WAV; the recording is still written."""

    def derive(recording_dir: Path, frames: list[bytes | None]) -> dict:
        wav: dict[str, str] = {}
        info: dict[str, dict] = {}
        for decoder in decoders:
            name = wav_name(decoder)
            try:
                pcm = decoder.decode_frames(frames)
            except CodecError as exc:
                info[decoder.name] = {"version": decoder.version, "file": None, "error": str(exc)}
                continue
            write_wav(Path(recording_dir) / name, pcm)
            wav[decoder.name] = name
            info[decoder.name] = {"version": decoder.version, "file": name, "error": None}
        return {"wav": wav, "decoders": info}

    return derive
