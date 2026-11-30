# Stream report, schema 1

`m17bench.streams.analyse(stream, *, module, synthetic_timing=False, own_call=None)` turns one assembled stream into
a JSON-ready dict. The store adds `id`, `files` and `decoders`; everything below comes from `analyse`. These keys are
the agent-facing contract: change them only with a schema bump.

## Example

```json
{"schema": 1, "link": "m17-m17", "module": "T", "sid": "ac2b", "src": "N0CALL", "dst": "BROADCAST",
 "type": {"raw": "0x0005", "mode": "stream", "data": "voice", "encryption": "none", "can": 0, "signed": false},
 "meta": {"kind": "text", "text": ""}, "started_utc": "2026-11-29T15:45:32.086793Z", "duration_s": 3.083,
 "ended_by": "end_bit", "packets": 79,
 "frames": {"first_fn": 0, "last_fn": 77, "expected": 78, "ok": 78, "missing": [], "repeats": 0, "conflicts": 0,
  "late": 0, "crc_fail": 0, "trailer": 1, "lsd_changes": 0, "lsd_changes_illegal": 0, "auth": 0, "sig": 0},
 "timing": {"interarrival_ms": {"mean": 40.0, "p50": 40.0, "p95": 47.1, "max": 61.3}, "late_frames": 0},
 "self": false, "verdict": {"whole": true, "reasons": []}}
```

## Fields

| Field | Meaning |
| ----- | ------- |
| `schema` | Always `1` for this layout |
| `link` | The link the stream came in on, e.g. `m17-m17` |
| `module` | Reflector module letter, or `null` |
| `sid` | Stream ID, 4 lower-case hex digits |
| `src`, `dst` | Decoded callsigns from the first packet's LSD; `BROADCAST` for the broadcast address |
| `type.raw` | The TYPE field as `0x` plus 4 hex digits |
| `type.mode`, `data`, `encryption`, `can`, `signed` | TYPE split into its parts (see `StreamType`) |
| `meta` | `{"kind": "text", "text": ...}` with the META text assembled from all good packets; other kinds give `{"kind", "hex"}`; `encrypted` when the stream is encrypted |
| `started_utc` | Wall-clock arrival of the first packet, ISO 8601 with microseconds and `Z` |
| `duration_s` | First to last arrival, seconds (3 decimals). With `synthetic_timing`, `expected` x 40 ms |
| `ended_by` | `end_bit`, `timeout`, `new_sid` or `stopped` (from the assembler) |
| `packets` | Every packet received for the stream, trailers and repeats included |
| `frames.first_fn`, `last_fn` | Frame numbers of the first and last in-sequence frame. `last_fn` is never a trailer |
| `frames.expected` | Slots from first to last in-sequence frame |
| `frames.ok` | Distinct slots received with a good CRC |
| `frames.missing` | Frame numbers in that range with no good copy |
| `frames.repeats`, `conflicts`, `late`, `crc_fail`, `trailer`, `auth`, `sig` | Packet counts per class (table below) |
| `frames.lsd_changes`, `lsd_changes_illegal` | LSD changes between good packets, and those that break the rule |
| `timing` | `null` with fewer than 2 packets or with `synthetic_timing` (imports without arrival times) |
| `timing.interarrival_ms` | Mean, median, 95th percentile (linear interpolation) and max gap between consecutive packets, 1 decimal |
| `timing.late_frames` | Frames whose first copy arrived more than 60 ms after its slot; slot 0 is the first packet's arrival, 40 ms per slot |
| `self` | True when `src` equals the `own_call` passed in (our own transmission) |
| `sent_by` | Added by the recording store: the send id when the bench itself sent the stream, else `null` ([recording format](recording-format.md)) |
| `verdict.whole` | See the verdict rule |
| `verdict.reasons` | One plain sentence per failure, e.g. `3 frames missing: 12, 13, 40` |

## Packet classes

`classify_packets(stream)` gives one `PacketClass(index, fn, frame_number, cls, slot, missing, lsd_change,
lsd_change_illegal)` per packet in arrival order. `slot` is the frame number unwrapped across `0x7FFF` -> 0, so it
only grows; trailers, auth and sig have no slot.

| Class | When |
| ----- | ---- |
| `ok` | Good CRC, the next expected frame (or the first packet) |
| `wrap` | As `ok`, crossing `0x7FFF` -> 0 |
| `gap` | FN jumped by k > 1; `missing` lists the k - 1 skipped frame numbers |
| `repeat` | FN and payload already seen (a re-sent end-bit frame is a repeat, not a trailer) |
| `conflict` | FN already seen with a different payload; the first is kept |
| `late` | FN below the highest seen and not seen before (out of order) |
| `crc_fail` | CRC wrong; its FN is not trusted for sequencing |
| `trailer` | End bit set and FN out of sequence: after an end-bit frame was already seen, FN 0 when the stream already has frames, or a FN not ahead of the highest. Observed on air as a `0x8000` packet after the sender's last frame |
| `auth`, `sig` | Signed streams (TYPE bit 11) only: the Authentication Frame `0x7FFB` and the signature frames `0x7FFC`, `0x7FFD`, `0x7FFE`, `0xFFFF`. On unsigned streams these FNs are ordinary frames |

`lsd_change` is a marker beside the class: the packet's LSD differs from the previous good packet's. It is
`lsd_change_illegal` unless only META changed and the slot is a multiple of 6 (a superframe boundary).

## Verdict rule

`verdict.whole` is false on any missing frame, conflict, CRC failure, out-of-order (`late`) frame or timing-late frame.
Repeats, trailers, LSD changes and the `ended_by` reason never fail it. A stream with no in-sequence frames is not
whole.

## Codec frames

`codec_frames(stream, decode_bad=False)` gives two 8-byte Codec 2 3200 frames per slot (earlier first) from the first
to the last in-sequence slot: `None, None` for a missing slot, repeats once, a conflict's first payload, trailers,
auth and sig left out. A slot whose only copy failed its CRC is `None, None` unless `decode_bad`.

## Compare

`compare(a, b, *, align="fn")` takes two lists of `(slot, payload16)`. `align="auto"` shifts `b` by the offset that
matches the most payloads. Keys: `matched` (equal frames), `expected` (slots on either side), `first_mismatch` (slot,
or `null`), `bit_errors` (total Hamming distance of differing frames), `offset` (`b_slot = a_slot + offset`), `whole`
(every frame of the shorter side matches), and `frames`, one per slot with `status` `equal`, `differ` (with `bits`,
the distance per 8-byte half), `missing_a` or `missing_b`. With `payloads=True` each frame also carries `a` and `b`,
its two payloads in hex (`null` on a missing side).

The decoder check (`compare_decoders(frames, decoders)`, `m17bench compare A --decoders`, `"decoders": true` on
`POST /api/compare`) is a separate block: `decoders` (each decoder's `name` and `version`, in preference order) and
`pairs`, one per two decoders, with `a`, `b` (the decoder names), `samples`, `max_abs`, `rms` and `snr_db` (`null` when
the two decodes are identical). See [the decoder check](../features/codecs/README.md#decoder-check).
