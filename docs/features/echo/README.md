# Delayed echo

**Status:** shipped: `m17bench echo on|off|set` and `PUT /api/echo` drive the daemon's echo controller
(`src/m17bench/tx/echo.py`); its state is the `echo` block of `GET /api/status` and every step is an `echo` event.
Before using it on air, read [on the air](../../guide/on-air.md).

Echo answers "what does my radio sound like through this reflector?": key up, talk, let go, and a couple of seconds
later the bench plays back what it heard. The replay is an ordinary [send](../transmit/README.md#sending) with
`origin` `echo`: it goes through the transmit guard and every interlock, and is kept as a
[self recording](../transmit/README.md#self-recordings) like any other. Echo never builds a packet itself.

## Off at every start, and never arming

Whether echo is on is never saved: like arming, it is off whenever the daemon starts. Turning it on does not arm
sending either; with sending disarmed every echo is refused with `disarmed` and nothing goes out. Arm with
`m17bench arm` first. Turning echo off drops an echo still waiting.

## Which streams are echoed

When a received stream closes on a link (recorded or not), echo takes the first rule that applies:

| Rule | Outcome |
| ---- | ------- |
| Echo is off | Nothing, no event |
| The source is not in `sources` (empty: the operator callsign only) | `skipped`, reason `not_allowed` |
| We sent the stream (its stream id, or its first six payloads, match a send in the last 10 minutes), or its META text starts `ECHO ` (an echo made by this or another bench) | `skipped`, reason `ours` |
| It has no voice payloads | `skipped`, reason `empty` |
| Its payloads last longer than `max_s` | `skipped`, reason `too_long` |
| Otherwise | It becomes the one pending echo: `waiting` |

There is only one pending echo. A newer stream that passes the rules replaces it (`replaced` for the old one), and
the pending echo's source keying up again drops it (`dropped`, reason `new_stream`), so a long over is echoed once,
after its end. When the delay is up the `ours` and `not_allowed` rules are checked again (a send of ours may have
been recorded since the close, or `sources` may have changed), and a stream that now fails is `skipped`. `delay_s` after the close the bench sends the stream's payloads (missing frames left out) on
`target`, or on the link the stream came from: `replaying` with the `send` id, then `sent`, `refused` (reason: the
guard's code, such as `disarmed`, `module_busy` or `too_soon`), `stopped` or `failed` when the send ends. A send the
guard refuses at once is `refused` straight away.

The replay's SRC is the operator callsign and its DST the link's reflector module, as for any send. With `meta`
`text` it carries the META text `ECHO <original source>`; with `keep` it carries the original stream's first META
field unchanged, for byte-exact LSD checks. Because `keep` copies the original META, a `keep` echo carries no
`ECHO ` marker: two benches echoing the same module in `keep` mode can still echo each other once more.

## Settings

The config's `echo` block, changed with `m17bench echo set` or `PUT /api/echo` and saved:

| Key | Default | Meaning |
| --- | ------- | ------- |
| `delay_s` | 2.0 | Seconds from the stream's close to the replay, 0.5 to 60 |
| `sources` | `[]` | Callsigns to echo; empty means the operator callsign only. `*` is refused: it is kept for the reflector listener, not built yet |
| `max_s` | 20 | The longest stream to echo, in seconds; at most `tx.max_stream_s` |
| `target` | `null` | The link to replay on; `null` is the link the stream came from |
| `meta` | `text` | `text` (META text `ECHO <src>`) or `keep` (the original META field) |

## State and events

`echo` in `GET /api/status` (and the answer to `PUT /api/echo`) is `enabled`, the five settings, `state` (`idle`,
`waiting`, `replaying`), `pending` (the echo waiting: `link`, `src`, `sid`, `frames`, `due_in_s`; else `null`) and
`recent` (the last ten outcomes, newest first, as their events).

Each step is an `echo` event: `phase` (`skipped`, `waiting`, `replaced`, `dropped`, `replaying`, `sent`, `refused`,
`stopped`, `failed`), `link`, `src`, `sid` (the received stream's id), `reason` where the phase has one, and `send`
from `replaying` on. `waiting` also carries `delay_s`. The send itself comes as `send_started` and `send_finished`
with `origin` `echo`.

## Not yet

A live (overlapping) delay, `*` sources and echo on the reflector listener, and the Echo screen in the web view come
in a later release.
