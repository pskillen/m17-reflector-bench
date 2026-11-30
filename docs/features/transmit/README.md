# Transmit

**Status:** shipped: the daemon holds the guard and a sender; `m17bench arm` / `disarm` / `stop` / `send` and
`POST /api/tx/arm`, `/disarm`, `/stop` and `POST /api/sends` drive them; links switch to talk mode while armed; every
stream sent is kept as a self recording. Before sending on air, read [on the air](../../guide/on-air.md).

Every stream the bench sends goes through one object, the transmit guard (`src/m17bench/tx/guard.py`). It holds the
interlocks below and the package's only stream write (repo hard rule 3, held by `tests/test_one_transmit_path.py`). A
sender asks for a permit with `acquire`, hands each packet to `transmit`, and ends with `release`.

## Interlocks

Each refusal raises `Refusal` with a `code` and a message saying what to do. Separately from the guard, the API
refuses arming and sending from the [public URL](../public-access/README.md) unless the config allows it.

| Interlock      | Rule                                                                                                      | Code                          |
| -------------- | --------------------------------------------------------------------------------------------------------- | ----------------------------- |
| Callsign       | The operator callsign (or a per-send override) is set, matches the reflector callsign pattern and encodes (at most 9 characters) | `no_callsign`, `bad_callsign` |
| Armed          | Disarmed when built; `arm()` for `tx.arm_minutes` (default 30, 1-240), then it disarms                     | `disarmed`                    |
| Public target  | A reflector whose address is not loopback or a private LAN range needs its configured host in `tx.public_ok` | `public_unacknowledged`     |
| Busy module    | A stream is open on the target module, or one was heard less than 1 s ago: wait up to 10 s, then refuse    | `module_busy`                 |
| Length         | Frames x 0.04 s is at most `tx.max_stream_s` (default 30, 1-120)                                            | `too_long`                    |
| Spacing        | At least 5 s from the end of our last stream to the start of the next                                     | `too_soon`                    |
| Duty           | Our airtime in the trailing 600 s plus this stream is at most 25 % of 600 s, and fewer than 40 streams in the trailing hour | `duty_limit`   |
| Concurrency    | One permit at a time, across all links                                                                    | `busy_sending`                |
| Link           | The target link is linked in talk mode: wait up to 10 s, then refuse                                      | `link_not_ready`              |

The spacing, duty, quiet and wait figures are fixed constants (`TxLimits`), not config. `transmit` also refuses, with
code `bad_packet`, any packet that does not fit its permit: a different stream id or SRC, a frame number out of order,
more frames than the permit allows, anything but the end frame once stopping, anything after the end frame or after
release, and any packet-mode (`M17P`) datagram (no packet mode in this version).

## States

| State                | Meaning                                                            |
| -------------------- | ------------------------------------------------------------------ |
| `disarmed`           | Nothing may be sent. Every start of the bench is disarmed          |
| `armed`              | A send may start                                                   |
| `waiting_for_module` | A send passed its checks and waits for a quiet module and a ready link; `stop()` or `disarm()` cancels it and nothing is sent |
| `transmitting`       | A permit is out; `stop()` or `disarm()` ends the stream within one frame |
| `cooling_down`       | Our last stream ended less than 5 s ago                            |

If the arming window ends during a stream, that stream finishes (it is at most `tx.max_stream_s`) and the guard then
disarms. Arming is never stored: a new guard, and so every start of the daemon, is disarmed. `Guard.state()` gives
`state`, `armed`, `armed_until_utc`, `remaining_s`, `callsign`, `current`, `limits` and `public_ok`, and every change
is reported to the `on_change` callback.

## Arming and talk mode

The daemon builds one guard (`Daemon.guard`) from the config's `tx` block and the operator callsign, and ticks it every
200 ms, which is when an arming window expires. Arm with `m17bench arm [--minutes M] [--public-ok HOST ...]` or
`POST /api/tx/arm`; arming needs a valid `operator_callsign` (else refused `no_callsign` or `bad_callsign`) and a
window of 1 to 240 minutes (else a usage error: 400, exit 2). `--public-ok` / `public_ok` adds reflector hosts to
`tx.public_ok` and saves the config. `disarm` ends the window now; `stop` ends the stream being sent within one frame
and leaves sending armed. A send still waiting for a quiet module is cancelled by `stop` (it ends `stopped`, with nothing sent) or `disarm`.

While armed, every running link is in **talk mode**: it sends `DISC`, then relinks with `CONN` only (mode `talk`); a
`conn-fallback` link only changes its mode. A link started while armed starts in talk mode. When the guard disarms
(by `disarm` or by expiry) the links relink as configured: `LSTN`, with the `CONN` fallback only if `lstn_fallback`
is on. When the daemon stops, the links send `DISC` and do not relink. Only a link `linked` in mode `talk` gives the guard an endpoint, so a send to a link that
is still relinking waits (`waiting_for_module`) and is refused `link_not_ready` after 10 s.

Each link's runtime gives the guard a `Target` (`LinkRuntime.target()`): the configured host, the address it resolved
to, the talk-mode endpoint, and the module's activity (a stream open now, and when a stream datagram was last heard,
on the guard's clock).

Every change of the guard's state is published on the event stream as `tx_state`, with exactly the keys of
`Guard.state()` (plus `type` and `utc`); `GET /api/status` carries the same object as `tx`. A refusal answers 409
`{"error": "<words>", "refusal": "<code>"}` from the API and exits 3 from the CLI, printing
`m17bench: refused (<code>): <words>` on stderr.

Config: the `tx` block in [the CLI reference](../../reference/cli.md#config).

## Sending

`m17bench send CLIP` (or `POST /api/sends`) sends a [clip](../clips/README.md) (`builtin:NAME`, `rec:ID`, a clip id,
or a `.wav`, `.c2` or `.bin` file, which the CLI adds to the clip store first) on a link: `--to LINK`, or the only
link the daemon has. The daemon resolves the clip and the link, runs every interlock but the busy module and the link
at once (a refusal answers 409 and nothing is sent), then sends in the background and answers 202 with the send's id.

The sender (`m17bench.tx.sender.Sender`) builds the stream and hands each packet to the guard; it never touches a
socket:

| Field | Value |
| ----- | ----- |
| Stream id | Random, 1 to `0xFFFF`, new for each pass |
| SRC | The callsign the guard checked: `operator_callsign`, or `--callsign` for this send |
| DST | `--dst`, else the reflector module: its designation (from the reflector's pings) left-justified in 8 characters, then the module letter, e.g. `M17-TST T`. No designation heard yet and no `--dst`: refused `link_not_ready` |
| TYPE | `0x0005`: stream, voice (Codec 2 3200), no encryption, META text |
| META | Zero; or `--meta TEXT` (at most 52 bytes of UTF-8) as text blocks, cycling one block per six frames, so META changes only where FN % 6 == 0; or (from code) 14 bytes as given |
| FN | From 0; the end bit on the last frame |

Packet k leaves at `t0 + k x 40 ms`, on absolute deadlines of the monotonic clock, so a late wake-up does not push the
rest of the stream later. `stop` (or `disarm`) marks the permit as stopping: the next packet is the last, with the end
bit, and the send ends `stopped`. A stream still being sent keeps its link in talk mode until its permit is released,
so even after a disarm the end-bit packet goes out on the `CONN` link it started on; then the link relinks to listen.
If the link drops mid-stream the send ends `refused` with `link_not_ready`.

`--repeat N` (1-10) sends the clip N times, `--gap S` apart (default and minimum: the 5 s spacing; a shorter gap is
refused `too_soon` at once). Each pass asks the guard again, so a later pass can be refused (say `duty_limit`), which
ends the send. `stop` or `disarm` between passes ends it too.

### Events

| Event | Fields |
| ----- | ------ |
| `send_started` | `send` (the id), `origin` (`api`, or `echo` for a [delayed echo](../echo/README.md)), `link`, `module`, `src`, `dst` (`null` until the designation is known), `frames`, `duration_s` (one pass), `passes`, `clip` (the clip id, or `null` for payloads given by code) |
| `send_finished` | `send`, `origin`, `outcome` (`done`, `stopped`, `refused`, `failed`), `refusal` (the code when refused), `error` (words), `recordings` (the self recordings' ids, one per pass that sent anything) |

The last ten sends, newest first, are `recent` in the tx state (`GET /api/status` `tx`, and every `tx_state` event):
the `send_started` fields plus `outcome`, `refusal`, `error`, `recordings`, `started_utc` and `finished_utc`.

`m17bench send --wait` subscribes to events, then posts the send, waits for its `send_finished` and prints each
recording's report (`--json`: one report per line). Exit 0 done, 1 stopped, 2 failed or timed out (`--timeout`,
default 120 s), 3 refused with the code on stderr. Without `--wait` it prints the send line, or the `send_started` body
with `--json`, and exits 0.

### Self recordings

What the bench sent is written as a recording of its own (arrival times are the send times, the peer is the
reflector), with `self: true` and `sent_by: <send id>` in the card and report. `self` still means "the source is the
operator callsign"; `sent_by` means "this bench sent it". A self recording is announced as `recording_changed`, never
as `stream_close`, so `m17bench wait --stream --from <your call>` waits for your radio, not for the bench.

`Sender.is_ours(stream)` tells whether a received stream is one the bench sent in the last 10 minutes: by its stream
id, or by the hash of its first six payloads (a copy a reflector forwarded under another stream id).
