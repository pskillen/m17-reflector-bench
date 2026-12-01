# Delayed echo

**Status:** shipped: `m17bench echo on|off|set`, `PUT /api/echo` and the web view's
[Echo screen](../web/README.md#screens) drive the daemon's echo controller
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

A reflector outside the LAN also needs confirming once, as for any send: until its host is in `tx.public_ok`, every
echo to it is refused with `public_unacknowledged`. The Echo screen shows a tickbox for each such reflector echo may
send to (its `target`, else every running link whose `off_lan` is true). Ticked, the confirmation goes with Arm; if
sending is already armed, Confirm re-arms for the time left with it. Either way the host is saved to `tx.public_ok`
and the tickbox goes. From the command line, `m17bench arm --public-ok <host>` does the same.

## Which streams are echoed

When a received stream closes on a link (recorded or not), echo takes the first rule that applies:

| Rule | Outcome |
| ---- | ------- |
| Echo is off | Nothing, no event |
| The source is not in `sources` (empty: the operator callsign only; see [matching sources](#matching-sources)) | `skipped`, reason `not_allowed` |
| We sent the stream (its stream id, or its first six payloads, match a send accepted in the last 10 minutes), or its META text starts `ECHO ` (an echo made by this or another bench) | `skipped`, reason `ours` |
| It has no voice payloads | `skipped`, reason `empty` |
| Its payloads last longer than `max_s` | `skipped`, reason `too_long` |
| Otherwise | It becomes the one pending echo: `waiting` |

### Matching sources

An entry without a suffix is a base call and answers every form of it: `N0CALL` echoes `N0CALL`, `N0CALL H`,
`N0CALL/P` and `N0CALL-7`. An entry with a suffix (after a space, `.`, `/` or `-`) answers only itself: `AB1CD P`
echoes `AB1CD P` but not `AB1CD` or `AB1CD H`. The operator callsign, used when `sources` is empty, follows the same
rule, so a bare operator call answers its own handhelds and hotspots whatever suffix they carry.

### Remembering our own sends

A send counts as ours from the moment the daemon accepts it (by its first six payloads), not only once the guard lets
it start; its stream id joins when it does. So a copy of an echo that closes while our own replay is still waiting
for the module is already recognised.

There is only one pending echo. A newer stream that passes the rules replaces it (`replaced` for the old one), and
the pending echo's source keying up again drops it (`dropped`, reason `new_stream`), so a long over is echoed once,
after its end. When the delay is up the `ours` and `not_allowed` rules are checked again (a send of ours may have
been recorded since the close, or `sources` may have changed), and a stream that now fails is `skipped`. `delay_s` after the close the bench sends the stream's payloads (missing frames left out) on
`target`, or on the link the stream came from: `replaying` with the `send` id, then `sent`, `refused` (reason: the
guard's code, such as `disarmed`, `module_busy` or `too_soon`), `stopped` or `failed` when the send ends. A send the
guard refuses at once is `refused` straight away.

The replay's SRC is the operator callsign and its DST the link's reflector module, as for any send. With `meta`
`text` it carries the META text `ECHO <original source>`; with `keep` it carries the original stream's META
unchanged, superframe by superframe, for byte-exact LSD checks: the block each superframe began with (where frame
number `% 6 == 0`), the previous block carried over a missing boundary, and the last block repeating to the end. META
still changes only on those boundaries. Because `keep` copies the original META, a `keep` echo carries no `ECHO `
marker; what stops two benches that heard the same over from echoing each other's replay is that each remembers the
payloads it accepted to send, and a replay of the same payloads is `ours`.

Limit of `keep`: the "ours" digest is the only guard against re-echoing in this mode, so it protects only one bench
from its own replays. A different echo bench that hears the replay cannot tell it from a real stream and, when its `sources` include the
replay's SRC, would echo it again. Echo is off by default; leave it off, or use `text`, wherever two echoing benches can hear each other.

## Settings

The config's `echo` block, changed with `m17bench echo set` or `PUT /api/echo` and saved:

| Key | Default | Meaning |
| --- | ------- | ------- |
| `delay_s` | 2.0 | Seconds from the stream's close to the replay, 0.5 to 60 |
| `sources` | `[]` | Callsigns to echo; a base call also answers its suffixed forms; empty means the operator callsign only. `*` is refused: it is kept for the reflector listener, not built yet |
| `max_s` | 20 | The longest stream to echo, in seconds; at most `tx.max_stream_s` |
| `target` | `null` | The link to replay on; `null` is the link the stream came from |
| `meta` | `text` | `text` (META text `ECHO <src>`) or `keep` (the original META, every superframe) |

## State and events

`echo` in `GET /api/status` (and the answer to `PUT /api/echo`) is `enabled`, the five settings, `state` (`idle`,
`waiting`, `replaying`), `pending` (the echo waiting: `link`, `src`, `sid`, `frames`, `due_in_s`; else `null`) and
`recent` (the last ten outcomes, newest first, as their events).

Each step is an `echo` event: `phase` (`skipped`, `waiting`, `replaced`, `dropped`, `replaying`, `sent`, `refused`,
`stopped`, `failed`), `link`, `src`, `sid` (the received stream's id), `reason` where the phase has one, and `send`
from `replaying` on. `waiting` also carries `delay_s`. The send itself comes as `send_started` and `send_finished`
with `origin` `echo`.

## Not yet

A live (overlapping) delay, and `*` sources and echo on the reflector listener, come in a later release.

## Decisions

- **Echo is client-mode.** The bench, linked to a reflector module as a client, repeats a stream it heard back into
  that module after a delay. It is off by default and off at every start.
- **The echo first intended is a different thing.** There a hotspot links to the bench itself and hears its own
  transmission come back; that belongs with reflector mode, tracked in
  [issue 4](https://github.com/pskillen/m17-reflector-bench/issues/4). Whether client-mode echo stays once reflector
  mode exists is decided there.
