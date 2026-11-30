# Codecs

**Status:** shipped: Codec 2 3200 decoding to a WAV per recording through the c2fx command-line tools or a system
libcodec2; `decoders`, `decode`, `compare` and `reanalyse` commands; a [decoder check](#decoder-check) (`compare A --decoders`, and `POST /api/compare`). Encoding makes [clips](../clips/README.md) from WAV files (`codec.encoders()`, `read_wav`, `prepare_pcm`).

M17 voice streams carry Codec 2 3200 bit/s: two 8-byte (64-bit) frames per 40 ms stream frame, each 160 samples of
8 kHz audio. The bench has no codec of its own; it drives one of these backends, in this order of preference:

| Backend | What it is | How it is found | Version shown |
| ------- | ---------- | --------------- | ------------- |
| `c2fx` | The `c2fx_enc` and `c2fx_dec` host tools from a [c2fx](https://github.com/pskillen/c2fx) checkout | `M17BENCH_C2FX_CLI`, else `codec.c2fx_cli` in the config, names the build folder holding both tools | The checkout's exact tag (`git describe --tags --exact-match`), else `cli` |
| `libcodec2` | A Codec 2 library already installed on the system | `codec.libcodec2`: `"auto"` (default) finds it by name; a path loads that file; `"off"` disables it | `system` |

To build c2fx's tools: `make build/c2fx_enc build/c2fx_dec` in a c2fx checkout, then set `codec.c2fx_cli` to its
`build` folder. For libcodec2 the bench probes the library's modes for the one with 160 samples and 64 bits per frame
rather than assuming a mode number; a library without one is reported as not found.

`m17bench decoders` shows what was found and, for each backend that was not, why.

## Per recording

Every recording written by `capture` or `import` is decoded by every backend found, giving `audio.c2fx.wav` and/or
`audio.libcodec2.wav` (mono, 16-bit, 8 kHz) beside the packets. The report names them in `files.wav` and describes each
backend in `decoders` ([recording format](../../reference/recording-format.md)). With no backend, recordings are still
written with `files.wav` empty, and `capture` prints one warning when it starts. A backend that fails on a recording is
listed in `decoders` with its `error` and leaves no WAV; the recording is kept.

`m17bench reanalyse <id>` (or `--all`) rebuilds the report, `payload.c2` and the WAVs from `packets.ndjson`, keeping the
previous report as `report.prev.json`; use it after installing a decoder or upgrading the bench.

## Lost frames

A slot with no usable packet gives two lost frames. Both backends emit 20 ms of silence for each, so every WAV has the
same length for the same recording:

- `c2fx`: `c2fx_dec` has no lost-frame input, so the present frames are decoded in one run (the decoder state carries
  across the gap) and silence is spliced in where each lost frame was.
- `libcodec2`: lost frames are silence; the library is not called for them.

## Offline commands

- `m17bench decode <id|folder|file.m17s|file.c2|file.bin> [--decoder NAME] [-o out.wav]` decodes to one WAV.
- `m17bench compare A B [--align fn|auto] [--include-trailers] [--json]` compares two streams' payloads frame by frame
  ([compare](../../reference/report.md#compare)); a side is a recording, an `.m17s`, a `.c2` (8-byte frames, paired) or
  a `.bin` (16 bytes per stream frame). Exit 0 when the shorter side matches entirely, 1 when not, 2 on an error.
- `m17bench compare A --decoders [--json]` is the [decoder check](#decoder-check) on one side.

## Decoder check

Two takes can carry the same bits and still sound different, because the audio also depends on the decoder: another
Codec 2 build, or another way of handling a lost frame. The decoder check separates the two causes. It gives the same
codec frames (lost frames included) to every decoder found, and for each pair compares the audio sample by sample over
the shorter length:

| Field | Meaning |
| ----- | ------- |
| `samples` | How many 8 kHz samples were compared |
| `max_abs` | The largest difference between the two at any sample |
| `rms` | The root mean square of the difference |
| `snr_db` | The two decodes' mean power over the difference's power, in dB; `null` when they are identical |

A high SNR (tens of dB) means the decoders agree and a difference heard between two takes is in the bits; compare the
takes frame by frame for that. A low one means the decoders themselves differ. The check needs two decoders (the c2fx
CLI and libcodec2); with fewer it is an error naming what was found. Output shape:
[compare](../../reference/report.md#compare).

Details: [CLI](../../reference/cli.md).

## Licences

- **c2fx** is MIT and ours. Its NOTICE records that its quantizer table values come from Codec 2 and that an MIT grant
  for them from the Codec 2 authors is still an open item (not yet requested). The bench only runs c2fx's tools; it
  holds no codec code or tables.
- **libcodec2** is LGPL. It is never bundled or required: the bench loads it with `ctypes` only if it is already
  installed.

## Known gaps

- Codec 2 is reached through c2fx's command-line tools or libcodec2. An in-process c2fx Python binding is wanted
  ([issue 7](https://github.com/pskillen/m17-reflector-bench/issues/7)).
