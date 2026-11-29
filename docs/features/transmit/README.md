# Transmit

**Status:** guard only, not yet reachable. `m17bench.tx.guard.Guard` exists with every interlock and its tests; no
command, route or link sends through it yet.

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

Config: the `tx` block in [the CLI reference](../../reference/cli.md#config).
