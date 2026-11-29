# Command line

`m17bench [--config FILE] <command> ...`. The config defaults to `~/.config/m17-reflector-bench/config.json`; a missing
file gives the defaults. Every command that touches recordings takes `--data DIR` (see
[recording format](recording-format.md) for the default).

## Exit codes

| Code | Meaning |
| ---- | ------- |
| 0 | Done |
| 1 | A negative answer: `report` of a recording that is not whole |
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
| `import <file\|dir> [--module T] [--json]` | Imports `.m17s` files; prints one line (or one `recording` event) per recording |

## Config

```json
{"operator_callsign": "N0CALL", "link_suffix": "B", "data_dir": "~/m17-data",
 "capture": {"only_sources": []}, "codec": {"c2fx_cli": null, "libcodec2": "auto"}}
```

The callsign comes from `--callsign`, else `operator_callsign`; with neither, `capture` exits 2 with "set a callsign:
--callsign or operator_callsign in config". `--only-sources` overrides `capture.only_sources`. Unknown keys are kept
when the bench saves the file.
