# Client link

**Status:** shipped as a library (`m17bench.links`), used by [`m17bench capture`](../capture/README.md).

A client link joins one module of one reflector and receives what passes through it. It is **listen-only by
construction**: the link can send only `LSTN`, `CONN`, `PONG` and the 10-byte `DISC`, all through one private method
that raises `ControlSendRefused` on anything else. It has no method that sends a stream (`M17 `) or packet-mode
(`M17P`) datagram. While sending is armed the link switches to talk mode (below) and lends its socket to the
[transmit guard](../transmit/README.md), the one transmit path. Protocol facts: [protocol sources](../../reference/protocol-sources.md) (Part II).

## Callsign

`link_callsign("N0CALL")` gives `"N0CALL  B"`: the operator's callsign padded to eight characters, then a one-letter
suffix (default `B`). The operator part must match the pattern the mrefd README documents (an optional digit, one or
two letters, one or two digits, one to four letters, then an optional suffix after a space, `.`, `/` or `-`), so
`TEST` is refused with `CallsignError`.

## States

| State       | Meaning                                                                                  |
| ----------- | ---------------------------------------------------------------------------------------- |
| `idle`      | Built, not started                                                                       |
| `linking`   | Sending `LSTN` (or `CONN`) until the reflector answers, waiting longer after each silence |
| `linked`    | The reflector answered `ACKN`; streams arrive                                            |
| `relinking` | Nothing received for `dead_s`, or the reflector sent `DISC`; running the link sequence again |
| `refused`   | The reflector answered `NACK`; `refused_reason` says why. The link does not retry       |
| `stopped`   | `stop()` finished                                                                        |

`LinkStatus` also carries the mode, the reflector's designation (read from its `PING`s, such as `M17-M17`), the relink
count, the monotonic time of the last packet received and the reflector's resolved address (`peer_address`).

## Modes

| Mode            | Sent to link | When                                                                    |
| --------------- | ------------ | ----------------------------------------------------------------------- |
| `listen`        | `LSTN`       | Disarmed, and the reflector accepts a listen-only link                  |
| `conn-fallback` | `CONN`       | Disarmed, the reflector refused or ignored `LSTN` and `lstn_fallback` is on |
| `talk`          | `CONN` only  | Sending is armed (`set_talk(True)`)                                     |

With `lstn_fallback` on (the default), a reflector that refuses `LSTN` gets a `CONN` link even while sending is
disarmed (`conn-fallback`); the guard has no endpoint in that mode, so nothing can be sent. "`CONN` only while armed"
therefore holds only with `lstn_fallback` off. Arming moves every running link to `talk`, public ones included, before
`tx.public_ok` is consulted; a send to an unacknowledged public host is still refused `public_unacknowledged`.

`set_talk(talk)` changes the wanted mode. A linked link in the wrong mode sends `DISC` (retried as on stop), then runs
the link sequence again; that is not counted as a relink. A `conn-fallback` link becoming talk is already a `CONN`
client, so only its mode changes. A link left `refused` tries again when the mode changes. Only a link `linked` in
mode `talk` has a transmit endpoint (the private `_tx_endpoint()`, which only the daemon's `LinkRuntime.target()`
hands to the guard); `listen` and `conn-fallback` never do.

## Listen-only and the fallback

The link first asks for a listen-only link with `LSTN` (mode `listen`). If the reflector refuses it, or ignores
`silent_tries` (3) of them, and `lstn_fallback` is on (the default), the link asks again with `CONN` (mode
`conn-fallback`). Some reflectors never answer `LSTN` at all, neither `ACKN` nor `NACK`, while answering `CONN` at
once; without this the link would ask with `LSTN` forever. `fallback_reason` on the status says which happened ("the
reflector did not answer a listen-only link request" or "the reflector refused a listen-only link"), and the web view
shows it on the link card. A link whose `LSTN` was ignored relinks with `CONN` straight away, so a dead link does not
spend another three silences on `LSTN`. If `CONN` goes unanswered too (the reflector may simply be down), the link
goes back to `LSTN` and keeps alternating, three of each, until one is answered. A `CONN` client is a full client in the
reflector's eyes, so the reflector would accept streams from it; the bench still sends none, because the link has no
way to. Turn the fallback off to insist on listen-only while disarmed.

The fallback is a per-link config key, `lstn_fallback` (default `true`), settable in the config file, through
`PUT /api/links/{id}` (a change relinks a running link) and, for the foreground command, with
`capture --no-lstn-fallback`. Off keeps the link listen-only while sending is disarmed: a reflector that refuses
`LSTN` leaves the link `refused` and never sees a `CONN`.

On refusal the user sees a plain reason:

- "the reflector refused module T": the module does not exist, a gatekeeper refused the callsign, or both requests
  were refused;
- "the reflector refused a listen-only link to module T": `LSTN` was refused and the fallback is off (an encrypted
  module refuses `LSTN`).

## Backing off

An unanswered `LSTN` or `CONN` is resent after `retry_s` (5 s), and each further silence doubles the wait, up to
`retry_max_s` (5 minutes): 5, 10, 20, 40, 80, 160, 300, 300 s... A reflector that is down, or that drops our
requests, hears from the bench about once every five minutes rather than every five seconds. Any answer (`ACKN` or
`NACK`) resets the wait to `retry_s`, as does a change of mode (arming or disarming), which also asks again at once
instead of waiting out the current wait. Failing to resolve or open a socket for the reflector backs off the same way.

## Keep-alive, dead links and disconnect

The reflector sends `PING` every 3 s; the link answers each with `PONG` and also sends its own `PONG` every `pong_s`.
The link never sends `PING`. With nothing received for `dead_s`, the link closes its socket, counts a relink and
starts again, resolving the host afresh. A `DISC` from the reflector needs no answer; the link relinks.

`stop()` sends `DISC` every `disc_retry_s` until the reflector's 4-byte `DISC` acknowledgement, giving up after
`disc_tries`, then reports `stopped`.

Datagrams from any address other than the reflector are dropped and counted (`ClientLink.dropped`). Control packets
are handled inside the link; every other datagram goes to `on_datagram` with its monotonic and UTC arrival times.

## Timers

| Timer          | Default | Use                                 |
| -------------- | ------- | ----------------------------------- |
| `retry_s`      | 5 s     | First wait before resending `LSTN`/`CONN`; doubles on each silence |
| `retry_max_s`  | 300 s   | Longest wait between resends        |
| `silent_tries` | 3       | Unanswered `LSTN`s before `CONN` (and `CONN`s before `LSTN` again) |
| `pong_s`       | 10 s    | Our own keep-alive `PONG`           |
| `dead_s`       | 30 s    | Silence before relinking            |
| `disc_retry_s` | 1 s     | Resend `DISC` on stop               |
| `disc_tries`   | 5       | `DISC` attempts before giving up    |

The reflector port defaults to 17000 and can be any other.

## Tests

`tests/links/` runs the link against a loopback fake reflector (`tests/loopback/fake_reflector.py`, our own code from
the Part II facts) on `127.0.0.1`, port 0, with timers scaled down. One test checks that after a full session every
datagram the fake received was `LSTN`, `CONN`, `PONG` or `DISC`.
