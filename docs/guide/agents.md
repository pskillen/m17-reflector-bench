# Driving the bench from an agent

This page is for scripts and coding agents that run the bench: what to call, what comes back, and how to tell a pass
from a failure. A person reading it gets the same picture. Before anything that transmits, read
[on the air](on-air.md): its rules bind an agent exactly as they bind you.

## Which surface when

| Surface | Use it for | Notes |
| ------- | ---------- | ----- |
| The CLI with `--json` | Almost everything: one command, one answer, an exit code | NDJSON on stdout, words for people on stderr. Daemon commands find the daemon through `<data>/daemon.json` |
| The HTTP API with a Bearer token | Long-lived clients, other languages, the event stream | `Authorization: Bearer <token>`, the token being the one line in `<data>/secret`. Works on loopback and the LAN only; the public URL refuses any `Authorization` header (403 `public_bearer`) on purpose, as it is for a person's browser. The contract is `GET /api/openapi.json`; see [API](../reference/api.md) |
| Files on disk | Bulk reading: many recordings, raw packets | One folder per stream under `<data>/recordings/`; see [recording format](../reference/recording-format.md). Read only; change things through the CLI or API so the daemon and the web view see it |

There is no MCP server in this version: the CLI and the HTTP API are the interface.

## Exit codes

| Code | Meaning |
| ---- | ------- |
| 0 | Done, or a positive answer (the stream is whole, the two streams match) |
| 1 | A negative answer: not whole, they differ, `wait` timed out, `send --wait` was stopped |
| 2 | An error: bad arguments, unknown recording, no daemon, a failed send |
| 3 | The transmit guard refused; `--json` prints `{"refusal": "<code>", "error": "<words>"}` |

Treat 1 as data, not as a crash: it is the answer to the question you asked.

## Recordings and the fields to test

`m17bench recordings ls --json` gives one card per line (newest first); `m17bench report <id> --json` the report.
The fields worth asserting on:

| Field | What to check |
| ----- | ------------- |
| `verdict.whole`, `verdict.reasons` | The overall pass, and one sentence per reason it failed |
| `frames.expected`, `frames.ok`, `frames.missing` | How many frames, how many arrived good, which did not |
| `frames.crc_fail`, `conflicts`, `late` | Damage, conflicting copies, out-of-order frames |
| `timing.late_frames`, `timing.interarrival_ms` | Frames more than 60 ms behind their slot; jitter (`null` for imports) |
| `started_utc` | When the first packet arrived, UTC to the microsecond |
| `self`, `sent_by` | `self`: the source is the operator callsign. `sent_by`: this bench sent it (a send id), else `null` |
| `src`, `dst`, `meta.text` | Who, to where, and the META text |

The full list is in the [report reference](../reference/report.md). Report keys only change with a schema bump.

## A worked loop: send, receive, compare

The question: does what the bench sends arrive intact somewhere else? Here the "somewhere else" is a second link the
bench holds, listening on a module or reflector that receives the first one's traffic (a linked module, a peer
reflector). It could as well be a radio or hotspot whose recording you import. The example uses `N0CALL` and the test
reflector `M17-TST`.

```bash
# 1. Once: the callsign every stream carries (a person's own call; refused while armed).
m17bench status --json | jq .operator_callsign
TOKEN=$(cat ~/.local/share/m17-reflector-bench/secret)
curl -s -X PUT -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"operator_callsign": "N0CALL"}' http://127.0.0.1:8770/api/settings

# 2. Arm sending (the links relink in talk mode).
m17bench arm --minutes 10 --json
# {"state": "armed", "armed": true, "armed_until_utc": "...", "callsign": "N0CALL", ...}   exit 0, or 3 with a refusal

# 3. Listen on the receiving link first: a stream that closed before wait started is not seen.
m17bench wait --stream --from N0CALL --link rx-link --timeout 60 --json > received.json &

# 4. Send about 2 s of test audio and wait for it to finish.
m17bench send builtin:test_transmission --to tx-link --wait --json > sent.json
# one report per pass, each with "sent_by": "<send id>" and "self": true    exit 0 done, 1 stopped, 2 failed, 3 refused

# 5. Collect the received report.
wait %1                                            # exit 0: received.json holds the report; 1: nothing in 60 s

# 6. Compare the two streams frame by frame.
m17bench compare "$(jq -r .id sent.json)" "$(jq -r .id received.json)" --align auto --json
# {"matched": 52, "expected": 52, "first_mismatch": null, "bit_errors": 0, "offset": 0, "whole": true, "frames": [...]}
# exit 0 whole, 1 differ, 2 error

# 7. Done.
m17bench disarm --json
```

`--align auto` lets the comparison find the frame offset when the receiver joined late or the reflector renumbered;
`offset` says what it found. A differing frame in `frames` carries `bits`, the bit errors in each half;
`missing_a` and `missing_b` say which side lacks a frame. To see whether two Codec 2 decoders hear the same bits
alike, `m17bench compare <id> --decoders --json` gives `pairs` with `max_abs`, `rms` and `snr_db`. Over HTTP the same
is `POST /api/compare` with `{"a": "<id>", "b": "<id>", "align": "auto"}`.

## Refusals

Every refusal exits 3 (409 over HTTP) with a code. None of them is a fault to retry blindly.

| Code | What it means | What to do |
| ---- | ------------- | ---------- |
| `no_callsign`, `bad_callsign` | No operator callsign, or one a reflector would not accept | Set `operator_callsign` (a person's own call); stop if you do not have one |
| `disarmed` | Not armed, or the arm ran out | `m17bench arm`, if your task allows sending |
| `public_unacknowledged` | The reflector is off the LAN and not in `tx.public_ok` | Stop and ask the person: naming a public host is their statement that they may test there |
| `module_busy` | Someone is using the module (heard in the last second, waited 10 s) | Wait well beyond a minute, then try once; never loop on it |
| `too_long` | The clip is longer than `tx.max_stream_s` | Use a shorter clip |
| `too_soon` | Less than 5 s since our last stream ended | Wait the rest of the 5 s |
| `duty_limit` | 25 % of the last 10 minutes, or 40 streams in the last hour, used | Pause; this limit is there for the other users |
| `busy_sending` | Another send is under way | Wait for its `send_finished` |
| `link_not_ready` | The link is not linked in talk mode after 10 s | Check `m17bench status`; the reflector may be down or refusing us |
| `bad_packet` | The guard stopped a packet that did not fit its permit | A bug in the bench: report it, do not retry |

Through the public URL two more appear, `public_route` and `public_transmit`: that URL is for a person's browser, and
an agent should use loopback or the LAN instead.

## Watching events

`m17bench watch [--types a,b]` prints every daemon event as one JSON line until stopped; `GET /api/events` is the same
as Server-Sent Events. Every event has `type` and `utc`. The ones an agent usually wants:

| Type | Key fields |
| ---- | ---------- |
| `stream_open` | `link`, `stream`, `sid`, `src`, `dst`, `module` |
| `stream_close` | `link`, `sid`, `recorded`, `id`, `src`, `frames`, `whole`, `ended_by`, `duration_s`, `counts` |
| `recording_changed` | `id`, `card`; the bench's own sends arrive only as this, never as `stream_close` |
| `tx_state` | The transmit state on every arm, disarm, expiry and send |
| `send_started`, `send_finished` | `send`, `link`, `frames`; then `outcome` (`done`, `stopped`, `refused`, `failed`), `refusal`, `recordings` |
| `link_status` | `link`, `state`, `mode`, `refused_reason` |

The full table is in the [API reference](../reference/api.md#events). A slow reader loses the oldest events (256 per
subscriber), so do not use the stream as a store: read recordings for the record.

## Lining up with an SDR capture

When the SDR workbench records the RF side of the same test, line the two up by time. `started_utc` is the arrival of
the first packet at the bench, UTC to the microsecond, and `packets.ndjson` has `utc_ns` for every packet. Convert the
workbench's run start and key-up times to UTC the same way and match within a second or so: the reflector, the
hotspot and the radio each add some delay, so expect the RF key-up and the bench's first packet to differ by tens to
hundreds of milliseconds, the same way round each time. Keep both machines on NTP.

## Etiquette

An agent is an operator on the module as much as a person is. Follow [on the air](on-air.md): use your own reflector
or a module set aside for tests, keep streams short (`builtin:test_transmission` is about 2 s), disarm as soon as the
run ends, and stop at once on `module_busy` or anything heard that is not yours. Echo is off by default; leave it off
unless the person asked for it. Never add a public host to `tx.public_ok`, or other people's calls to `echo.sources`,
on your own.
