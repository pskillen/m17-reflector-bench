# Transmit

**Status:** arming shipped: the daemon holds the guard, `m17bench arm` / `disarm` / `stop` and `POST /api/tx/arm`,
`/disarm`, `/stop` drive it, and links switch to talk mode while armed. Nothing builds a stream to send yet.

Every stream the bench sends goes through one object, the transmit guard (`src/m17bench/tx/guard.py`). It holds the
interlocks below and the package's only stream write (repo hard rule 3, held by `tests/test_one_transmit_path.py`). A
sender asks for a permit with `acquire`, hands each packet to `transmit`, and ends with `release`.

## Interlocks

Each refusal raises `Refusal` with a `code` and a message saying what to do.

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
| `waiting_for_module` | A send passed its checks and waits for a quiet module and a ready link |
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
and leaves sending armed.

While armed, every running link is in **talk mode**: it sends `DISC`, then relinks with `CONN` only (mode `talk`); a
`conn-fallback` link only changes its mode. A link started while armed starts in talk mode. When the guard disarms
(by `disarm`, by expiry, or because the daemon stops) the links relink as configured: `LSTN`, with the `CONN` fallback
only if `lstn_fallback` is on. Only a link `linked` in mode `talk` gives the guard an endpoint, so a send to a link that
is still relinking waits (`waiting_for_module`) and is refused `link_not_ready` after 10 s.

Each link's runtime gives the guard a `Target` (`LinkRuntime.target()`): the configured host, the address it resolved
to, the talk-mode endpoint, and the module's activity (a stream open now, and when a stream datagram was last heard,
on the guard's clock).

Every change of the guard's state is published on the event stream as `tx_state`, with exactly the keys of
`Guard.state()` (plus `type` and `utc`); `GET /api/status` carries the same object as `tx`. A refusal answers 409
`{"error": "<words>", "refusal": "<code>"}` from the API and exits 3 from the CLI, printing
`m17bench: refused (<code>): <words>` on stderr.

Config: the `tx` block in [the CLI reference](../../reference/cli.md#config).
