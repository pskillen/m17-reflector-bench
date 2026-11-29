"""Voice codec adapters: Codec 2 3200 decoders and encoders, WAV output and the recording ``derive`` hook."""

from m17bench.codec.audio import make_derive
from m17bench.codec.base import CodecError, Decoder, Encoder
from m17bench.codec.c2fx_cli import C2fxCli
from m17bench.codec.libcodec2 import LibCodec2
from m17bench.codec.registry import available, describe
from m17bench.codec.wavio import write_wav

__all__ = [
    "C2fxCli",
    "CodecError",
    "Decoder",
    "Encoder",
    "LibCodec2",
    "available",
    "describe",
    "make_derive",
    "write_wav",
]
