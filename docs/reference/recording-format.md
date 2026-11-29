# Recording format

`m17bench.store.RecordingStore` keeps one folder per stream. The card and report keys are API fields: later steps serve
them unchanged.

## Layout

```text
<data>/recordings/<YYYY>/<MM>/<id>/
  packets.ndjson   every datagram of the stream, read-only (the source of truth)
  payload.c2       the Codec 2 3200 frames, 8 bytes each
  report.json      the stream report (schema 1) plus id, files, decoders
  recording.json   the card: what a listing shows, plus label, notes and tags
  audio.<decoder>.wav   the voice decoded by one backend (audio.c2fx.wav, audio.libcodec2.wav); none if no decoder
  report.prev.json      only after `m17bench reanalyse`: the report it replaced
```

`<data>` is `--data`, else `data_dir` in the config, else `$XDG_DATA_HOME/m17-reflector-bench` or
`~/.local/share/m17-reflector-bench`.

A recording is written into `<id>.partial/` and renamed to `<id>/` only once every file is complete, so a reader never
sees half a recording. Folders ending `.partial` are never listed; one left behind by a crash can be deleted.

## Id

`<UTC start as YYYYMMDDTHHMMSS.mmmZ>-<module, or X>-<stream id as 4 hex digits>`, for example
`20261129T154532.086Z-T-ac2b`. A clash gets `-2`, `-3` and so on.

## Files

**`packets.ndjson`**: one JSON object per line, in arrival order:

```json
{"t_ns": 81234567890123, "utc_ns": 1795967132086793000, "peer": "192.0.2.1:17000", "len": 54, "hex": "4d313720..."}
```

`t_ns` is the monotonic arrival time, `utc_ns` the wall clock, `peer` the sender (`[addr]:port` for IPv6), `hex` the
whole datagram. The file is made read-only (`0444`) when written: reports, payloads and audio can all be rebuilt from
it (`m17bench.store.load_stream(folder)` gives the `Stream` back).

**`payload.c2`**: the usable codec frames of `codec_frames(stream)` joined, 8 bytes each; missing slots are left out.

**`report.json`**: the [stream report](report.md), with `self` set by the writer, plus:

| Key | Meaning |
| --- | ------- |
| `id` | The recording id |
| `files` | `{"packets": "packets.ndjson", "c2": "payload.c2", "wav": {"c2fx": "audio.c2fx.wav", ...}}`; `wav` maps each decoder name to its file, `{}` when no decoder was found |
| `decoders` | One entry per decoder tried: `{"c2fx": {"version": "0.2.1", "file": "audio.c2fx.wav", "error": null}}`; a decoder that failed has `file` `null` and its `error` |
| `import` | Imports only: `{"file": <source name>, "bad_lines": n}` |

**`recording.json`** (the card):

| Key | Meaning |
| --- | ------- |
| `id`, `link`, `module` | As in the report |
| `src`, `dst` | Source and destination callsigns |
| `started_utc`, `duration_s` | As in the report |
| `frames` | Distinct good frames (`frames.ok` in the report) |
| `whole` | The report's verdict |
| `self` | True when the source is the operator's own callsign |
| `label`, `notes`, `tags` | Set by `m17bench recordings label`; `null`, `null`, `[]` at first |
| `imported_from` | The source file name for imports, else `null` |
| `timing` | `measured` (real arrival times) or `synthetic` (imports: 40 ms spacing, report `timing` is `null`) |

**`audio.<decoder>.wav`**: mono, 16-bit, 8 kHz; 320 bytes (20 ms) per codec frame in `codec_frames(stream)`, lost
frames as silence, so each decoder's WAV has the same length. Rebuilt by `m17bench reanalyse`. See
[codecs](../features/codecs/README.md).

## Imported `.m17s` files

The older capture format: text, one 54-byte stream packet per line as hex, named
`<UTC YYYYMMDDTHHMMSS.ffffffZ>-<sid>.m17s`. Blank lines are skipped; a line that is not hex of a valid stream packet is
counted in `import.bad_lines` and skipped. A sibling `.json` summary is read only for `self`. With no arrival times,
packets are spaced 40 ms apart from the start time in the name; the peer is recorded as `0.0.0.0:0` and the link as
`import`.
