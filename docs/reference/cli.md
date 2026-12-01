# Command line

`m17bench [--config FILE] <command> ...`. The config defaults to `~/.config/m17-reflector-bench/config.json`; a missing
file gives the defaults. Every command that touches recordings takes `--data DIR` (see
[recording format](recording-format.md) for the default).

## Exit codes

| Code | Meaning |
| ---- | ------- |
| 0 | Done |
| 1 | A negative answer: `report` of a recording that is not whole, `compare` of streams that differ, `wait` that timed out, `send --wait` that was stopped |
| 2 | An error: bad arguments, no callsign, an unknown recording or link, a refused link, no daemon for a daemon command |
| 3 | The transmit guard refused (`arm`, `send`): stderr says `m17bench: refused (<code>): <words>`; with `--json` stdout has `{"refusal": code, "error": words}` |

## Daemon or store

`status`, `link`, `capture on|off`, `wait`, `watch`, `arm`, `disarm`, `stop`, `send` and `echo` talk to the running [daemon](../features/daemon/README.md),
found through `<data>/daemon.json` and the token in `<data>/secret`. With no daemon they exit 2 with "the daemon is
not running: start it with `m17bench serve`". The `recordings` commands and `report <id>` go through the daemon's
[API](api.md) when one is running on the data dir (so the web view and `watch` see changes), and read the store
directly when none is; the output is the same either way. `import`, `decode`, `compare`, `reanalyse` and `clip` always
work on the store directly.

## `--json`

With `--json`, commands print one JSON object per line (NDJSON) and nothing else on stdout. Messages for people go to
stderr.

## Commands

| Command | What it does |
| ------- | ------------ |
| `capture --host H [--port 17000] --module T [--callsign CALL] [--suffix B] [--no-lstn-fallback] [--data DIR] [--only-sources CALL,...] [--json]` | Links listen-only to one module and records every stream until Ctrl-C or SIGTERM. If the reflector refuses `LSTN` it links with `CONN` instead, unless `--no-lstn-fallback` is given: then it exits 2 with the refusal reason. One line per recording (`id  SRC → DST  frames  whole`); with `--json`, `{"event": "link", ...}` on every link state change and `{"event": "recording", "report": {...}}` per recording. On stop it writes what is still open, sends `DISC` and exits 0 |
| `report <id\|folder> [--json]` | The report in words, or the report JSON. Exit 1 when the recording is not whole |
| `recordings ls [--since UTC] [--src CALL] [--issues] [--json]` | Cards, newest first. `--since` takes an ISO prefix (`2026-11-29`, `2026-11-29T15:00`); `--issues` keeps those not whole; `--json` cards carry `counts` (as `GET /api/recordings` lists them), with or without the daemon |
| `recordings show <id> [--json]` | The card and the report; JSON is `{"card": ..., "report": ...}` |
| `recordings label <id> [--label L] [--notes N] [--tag T ...]` | Sets the label, notes or tags (`--tag` repeated replaces the tags) |
| `recordings rm <id> --yes` | Deletes the recording; without `--yes` it refuses (exit 2) |
| `recordings report <id> [--json]` | As `report <id>`: the report in words or JSON; exit 1 when not whole |
| `recordings files <id> [--get NAME [-o PATH]] [--json]` | Lists the recording's files (`packets.ndjson`, `payload.c2`, the WAVs, `report.json`, `recording.json`); JSON `{"id", "files": [...]}`. `--get` copies one out (default: `NAME` in the current folder); JSON `{"id", "file", "path"}` |
| `recordings prune [--dry-run] [--json]` | Applies [retention](../features/capture/README.md#retention) now: deletes recordings older than `capture.retention_days`, then the oldest until the tree fits `capture.max_gb`, never a labelled or tagged one. One `removed <id>` line each (`would remove` with `--dry-run`); JSON `{"removed": [id, ...], "dry_run": bool}` |
| `status [--json]` | The daemon: version, operator, decoders, recording count, the sending state and one line per link (`id  host:port module M  state  recording`). JSON is the `GET /api/status` object |
| `link add --host H --module T [--port 17000] [--id ID] [--no-capture] [--json]` | Adds a link to the daemon (saved to the config) and starts it. `--id` defaults to `<host>-<module>` in lower case. JSON is the [link object](api.md#routes) |
| `link rm\|up\|down <id> [--json]` | Removes, starts or stops a link. `up`/`down` do not change `enabled` in the config. JSON: the link object, or `{"removed": id}` for `rm` |
| `capture on\|off [--link ID] [--json]` | Turns recording on or off for one link, or every link without `--link`; saved as each link's `capture`. One line (or link object) per link |
| `wait --stream [--from CALL] [--link ID] [--timeout 60] [--json]` | Waits for the next stream the daemon **records** that matches (source callsign, any case; link id), then prints its report in words or JSON. Exit 0, or 1 when the timeout passes. Subscribe first, then transmit: a stream that closed before `wait` started is not seen |
| `arm [--minutes M] [--public-ok HOST ...] [--json]` | Arms sending for `M` minutes (1-240, default `tx.arm_minutes`; out of range exits 2); the daemon's links relink in [talk mode](../features/transmit/README.md#arming-and-talk-mode). `--public-ok` adds reflector hosts off the LAN to `tx.public_ok` (saved). Prints `sending armed  until <UTC> (<s> s)  as <CALL>`; JSON is the [tx state](api.md#routes). No usable operator callsign: exit 3 (`no_callsign`, `bad_callsign`) |
| `disarm [--json]` | Disarms now; links go back to listening. Prints `sending disarmed`, or the tx state as JSON |
| `stop [--json]` | Ends the stream being sent within one frame (and any passes still to come); sending stays armed. Prints the tx state line or JSON |
| `send CLIP [--to LINK] [--dst CALL] [--repeat N] [--gap S] [--meta TEXT] [--callsign CALL] [--wait] [--timeout 120] [--json]` | [Sends](../features/transmit/README.md#sending) a clip through the transmit guard (arm first). `CLIP` is `builtin:NAME`, `rec:ID`, a clip id, or a `.wav`, `.c2` or `.bin` file (added to the clip store first). `--to` defaults to the only link; `--dst` to the reflector module (`M17-TST T`); `--repeat` 1-10, `--gap` at least 5 s. Prints `sending <id>  <frames> frames (<s> s)  on <link> module <M>  <SRC> -> <DST>`; JSON is the `send_started` body. With `--wait` it waits for the send to finish and prints each self recording's report (JSON: one report per line): exit 0 done, 1 stopped, 2 failed or timed out, 3 refused |
| `echo [on\|off] [--json]` | Alone, shows the [delayed echo](../features/echo/README.md) state: `echo on\|off  <state>  delay <s> s  max <s> s  sources <calls>  meta <text\|keep>` (and the waiting echo, if any). `on` and `off` turn it on or off (it is off whenever the daemon starts; it never arms sending). JSON is the [echo state](api.md#routes) |
| `echo set [--delay S] [--sources CALL,...] [--max S] [--target LINK] [--meta text\|keep] [--json]` | Changes the echo settings, saved to the config's `echo` block. `--sources ""` and `--target ""` go back to the defaults (the operator callsign; the stream's own link). A bad value (for example `--sources '*'`) exits 2 with the reason and changes nothing |
| `watch [--types a,b]` | Prints every daemon event as one JSON object per line until Ctrl-C (exit 0). Types are those of the [event stream](../features/daemon/README.md#events) |
| `import <file\|dir> [--module T] [--json]` | Imports `.m17s` files; prints one line (or one `recording` event) per recording. Each gets the WAVs `capture` would give it |
| `decoders [--json]` | Lists the [codec](../features/codecs/README.md) backends, `c2fx` then `libcodec2`; with `--json` one `{"name", "found", "version", "path", "why_not"}` per line |
| `decode <id\|folder\|file.m17s\|file.c2\|file.bin> [--decoder NAME] [-o out.wav]` | Decodes to a WAV with the named backend, else the first found; default output `<name>.<decoder>.wav` in the current folder. Exit 2 when no decoder is found |
| `compare A B [--align fn\|auto] [--include-trailers] [--json]` | Compares two streams' payloads frame by frame. A side is a recording id or folder, an `.m17s`, a `.c2` (8-byte frames, paired into stream payloads) or a `.bin` (16 bytes per stream frame). `--include-trailers` appends a recording's trailer frames after its last slot. JSON is the [compare](report.md#compare) result. Exit 0 on a whole match, 1 on a mismatch, 2 on an error |
| `compare A --decoders [--json]` | The [decoder check](../features/codecs/README.md#decoder-check): decodes A with every decoder found and prints one line per pair (samples, largest difference, RMS, SNR). JSON is the decoder block in [compare](report.md#compare). Exit 0, or 2 on an error or with fewer than two decoders |
| `clip add FILE\|rec:ID [--gaps skip\|silence] [--no-normalise] [--json]` | Stores a [clip](../features/clips/README.md) from a `.wav` (encoded with the first encoder found), `.c2`, `.bin` or a recording. Prints `<id>  <frames> frames  <s> s  <name>`; JSON is the card. A bad or too-large file, a WAV with no encoder, or an unknown recording exits 2 with the reason |
| `clip ls [--json]` | The built-ins, then stored clips newest first: `<id prefix>  <kind>  <s> s  <name>`; with `--json` one card per line |
| `clip preview ID\|builtin:NAME [-o out.wav] [--decoder NAME]` | Decodes a clip to a WAV (default `<name>.<decoder>.wav` in the current folder) to hear what would be sent. Exit 2 when no decoder is found or the clip is unknown |
| `serve [--data DIR] [--lan ADDRESS] [--port N] [--tls\|--no-tls] [--allow-plain-http]` | Runs the [daemon](../features/daemon/README.md): every configured link, recording, and the [HTTP API](api.md) on `127.0.0.1`, or on the one private address `--lan` names (else `http.bind`); only loopback and the private LAN ranges the bench CA covers are accepted; wildcards, names, scoped IPv6, public and other special addresses are refused, exit 2 (port from `http.port`, default 8770; `--port 0` picks a free one). HTTPS by `http.tls` (`auto`: on for a LAN address) or `--tls`/`--no-tls`, with the bench's own CA ([LAN access](../features/lan-access/README.md)). Plain HTTP on a LAN address exits 2 unless `--allow-plain-http` (or `http.allow_plain_http: true`) is given, and then warns on stderr. Prints the address and `pair a browser: <link>` on a terminal, or `pair a browser: run m17bench pair` when the output is not a terminal; writes `<data>/daemon.json`, with `http.public_url` set also prints `public URL <url>`, `arming and sending from there: ALLOWED` or `refused`, and `public URL sign-in: ...` (`http.auth`; with `off`, a warning on stderr) ([public URL](../features/public-access/README.md)), and refuses (exit 2) while that file names a live process. Ctrl-C or SIGTERM stops it cleanly, exit 0 |
| `token [--rotate [--yes]]` | Prints the pairing token. `--rotate` writes a new one (asking first unless `--yes`); paired browsers and scripts must pair again |
| `pair [--json\|--no-qr] [--local]` | Prints the pairing link and a terminal QR code, for the running daemon's `http.public_url` (a link to its base, `https://<host>/<path>/?t=...`) or, without one, with `--local`, or when `http.auth` is `cloudflare` or `off` (then it says the public URL needs no pairing), its address (else the config's). `host`, `port` and `tls` are always the listener's. JSON `{"url", "host", "port", "tls", "token"}`. Notes such as "LAN is off", and a warning for plain HTTP on a LAN address, go to stderr |
| `tls show\|setup\|rotate-ca\|ca [-o FILE] [--der] [--json] [--yes]` | The bench CA: `show` changes nothing (exit 2 when there is none); `setup` makes the CA and server certificate if needed; `rotate-ca --yes` makes a new CA; `ca -o FILE [--der]` saves the CA certificate, PEM or DER. Prints the path, SHA-256 fingerprint and expiry; JSON `{"path", "fingerprint", "not_after", "written", "server": {"names", "not_after"}}` |
| `reanalyse <id> \| --all [--json]` | Rebuilds the report, `payload.c2` and the WAVs from `packets.ndjson`; the previous report is kept as `report.prev.json`, the card's label, notes and tags are kept |

## Config

```json
{"operator_callsign": "N0CALL", "link_suffix": "B", "data_dir": "~/m17-data",
 "capture": {"only_sources": [], "retention_days": null, "max_gb": null}, "codec": {"c2fx_cli": null, "libcodec2": "auto"},
 "links": [{"id": "m17-xxx-t", "kind": "client", "host": "<reflector>", "port": 17000, "module": "T",
            "capture": true, "enabled": true, "lstn_fallback": true}],
 "http": {"bind": "127.0.0.1", "port": 8770, "tls": "auto"},
 "tx": {"arm_minutes": 30, "max_stream_s": 30, "public_ok": []},
 "echo": {"delay_s": 2.0, "sources": [], "max_s": 20, "target": null, "meta": "text"}}
```

`links` and `http` are read by `serve`. A link `id` is 1-48 lower-case letters, digits, `.`, `_` or `-`; `kind` is
`client`; `module` is one letter; `lstn_fallback` (default `true`) links with `CONN` when the reflector refuses
`LSTN`, and `false` keeps the link listen-only ([client link](../features/client-link/README.md#listen-only-and-the-fallback)). `http.bind` is the listen address (`serve --lan` overrides it; the same rules apply) and `http.tls` is `auto`, `on`
or `off`; `http.allow_plain_http` (default `false`) lets `serve` use plain HTTP on a LAN address. `http.public_url` and
`http.public_allow_transmit` (default `false`) publish the daemon behind a reverse proxy; `http.auth` (`token`, the
default, `cloudflare` or `off`), `http.cloudflare` (`{"team", "aud"}`, needed for `cloudflare`) and `http.cookie_days`
(default 365) say how a browser signs in there; see [public URL](../features/public-access/README.md#config) before
setting them. The daemon writes the file back
(atomically, mode 0600) when links change through the API.

The callsign comes from `--callsign`, else `operator_callsign`; with neither, `capture` exits 2 with "set a callsign:
--callsign or operator_callsign in config". `--only-sources` overrides `capture.only_sources`. `codec.c2fx_cli` names a c2fx
`build` folder (the `M17BENCH_C2FX_CLI` environment variable overrides it); `codec.libcodec2` is `"auto"`, a library
path, or `"off"`. `capture.retention_days` (whole days) and `capture.max_gb` (decimal gigabytes of the whole
`recordings/` tree) turn on [retention](../features/capture/README.md#retention); `null`, the default, keeps
everything. `tx` sets the [transmit guard](../features/transmit/README.md): `arm_minutes` (1-240) is how long an arm
lasts, `max_stream_s` (1-120) the longest stream, and `public_ok` lists the reflector hosts (as configured on the link)
that may be sent to although they are not on the LAN. Arming itself is never stored. `echo` holds the
[delayed echo](../features/echo/README.md#settings) settings: `delay_s` (0.5-60), `sources` (callsigns; empty means
the operator callsign; `*` is refused), `max_s` (at most `tx.max_stream_s`), `target` (a link id or `null`) and `meta`
(`text` or `keep`); whether echo is on is never stored. Unknown keys are kept when the
bench saves the file.

## Worked example: link, wait, report

```bash
m17bench serve &                                   # the daemon; prints its address (and a pairing link on a terminal)
m17bench link add --host <reflector> --module T    # id <reflector>-t, linked listen-only, recording
m17bench status
m17bench wait --stream --from N0CALL --timeout 120 --json > report.json &
# ... key up as N0CALL on module T from a radio or hotspot ...
wait %2 && jq .verdict report.json                # exit 0: the report of the recorded stream
m17bench recordings files "$(jq -r .id report.json)" --get packets.ndjson
```

An agent does the same: start `wait` before transmitting, then read the report it prints; exit 1 means nothing
matching was recorded in time.
