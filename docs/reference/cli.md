# Command line

`m17bench [--config FILE] <command> ...`. The config defaults to `~/.config/m17-reflector-bench/config.json`; a missing
file gives the defaults. Every command that touches recordings takes `--data DIR` (see
[recording format](recording-format.md) for the default).

## Exit codes

| Code | Meaning |
| ---- | ------- |
| 0 | Done |
| 1 | A negative answer: `report` of a recording that is not whole, `compare` of streams that differ |
| 2 | An error: bad arguments, no callsign, an unknown recording, a refused link |

## `--json`

With `--json`, commands print one JSON object per line (NDJSON) and nothing else on stdout. Messages for people go to
stderr.

## Commands

| Command | What it does |
| ------- | ------------ |
| `capture --host H [--port 17000] --module T [--callsign CALL] [--suffix B] [--data DIR] [--only-sources CALL,...] [--json]` | Links listen-only to one module and records every stream until Ctrl-C or SIGTERM. One line per recording (`id  SRC → DST  frames  whole`); with `--json`, `{"event": "link", ...}` on every link state change and `{"event": "recording", "report": {...}}` per recording. On stop it writes what is still open, sends `DISC` and exits 0 |
| `report <id\|folder> [--json]` | The report in words, or the report JSON. Exit 1 when the recording is not whole |
| `recordings ls [--since UTC] [--src CALL] [--issues] [--json]` | Cards, newest first. `--since` takes an ISO prefix (`2026-11-29`, `2026-11-29T15:00`); `--issues` keeps those not whole |
| `recordings show <id> [--json]` | The card and the report; JSON is `{"card": ..., "report": ...}` |
| `recordings label <id> [--label L] [--notes N] [--tag T ...]` | Sets the label, notes or tags (`--tag` repeated replaces the tags) |
| `recordings rm <id> --yes` | Deletes the recording; without `--yes` it refuses (exit 2) |
| `import <file\|dir> [--module T] [--json]` | Imports `.m17s` files; prints one line (or one `recording` event) per recording. Each gets the WAVs `capture` would give it |
| `decoders [--json]` | Lists the [codec](../features/codecs/README.md) backends, `c2fx` then `libcodec2`; with `--json` one `{"name", "found", "version", "path", "why_not"}` per line |
| `decode <id\|folder\|file.m17s\|file.c2\|file.bin> [--decoder NAME] [-o out.wav]` | Decodes to a WAV with the named backend, else the first found; default output `<name>.<decoder>.wav` in the current folder. Exit 2 when no decoder is found |
| `compare A B [--align fn\|auto] [--include-trailers] [--json]` | Compares two streams' payloads frame by frame. A side is a recording id or folder, an `.m17s`, a `.c2` (8-byte frames, paired into stream payloads) or a `.bin` (16 bytes per stream frame). `--include-trailers` appends a recording's trailer frames after its last slot. JSON is the [compare](report.md#compare) result. Exit 0 on a whole match, 1 on a mismatch, 2 on an error |
| `serve [--data DIR] [--port N]` | Runs the [daemon](../features/daemon/README.md): every configured link, recording, and the [HTTP API](api.md) on `127.0.0.1` (port from `http.port`, default 8770; `--port 0` picks a free one). Prints the address and a pairing link, writes `<data>/daemon.json`, and refuses (exit 2) while that file names a live process. Ctrl-C or SIGTERM stops it cleanly, exit 0 |
| `reanalyse <id> \| --all [--json]` | Rebuilds the report, `payload.c2` and the WAVs from `packets.ndjson`; the previous report is kept as `report.prev.json`, the card's label, notes and tags are kept |

## Config

```json
{"operator_callsign": "N0CALL", "link_suffix": "B", "data_dir": "~/m17-data",
 "capture": {"only_sources": []}, "codec": {"c2fx_cli": null, "libcodec2": "auto"},
 "links": [{"id": "m17-xxx-t", "kind": "client", "host": "<reflector>", "port": 17000, "module": "T",
            "capture": true, "enabled": true}],
 "http": {"bind": "127.0.0.1", "port": 8770}}
```

`links` and `http` are read by `serve`. A link `id` is 1-48 lower-case letters, digits, `.`, `_` or `-`; `kind` is
`client`; `module` is one letter. `http.bind` is always `127.0.0.1` in this release. The daemon writes the file back
(atomically, mode 0600) when links change through the API.

The callsign comes from `--callsign`, else `operator_callsign`; with neither, `capture` exits 2 with "set a callsign:
--callsign or operator_callsign in config". `--only-sources` overrides `capture.only_sources`. `codec.c2fx_cli` names a c2fx
`build` folder (the `M17BENCH_C2FX_CLI` environment variable overrides it); `codec.libcodec2` is `"auto"`, a library
path, or `"off"`. Unknown keys are kept when the bench saves the file.
