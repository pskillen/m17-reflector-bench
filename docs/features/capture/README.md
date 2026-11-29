# Capture

**Status:** shipped: `m17bench capture` in the foreground, the recording store, offline `report`/`recordings`
commands, `.m17s` import and a WAV per decoder ([codecs](../codecs/README.md)). The [daemon](../daemon/README.md) runs the same capture for every configured link; retention comes later.

`m17bench capture --host <reflector> --module <module>` links to one module with a [client link](../client-link/README.md)
(listen-only: it sends only `LSTN`, `PONG` and `DISC`, or `CONN` if the reflector refuses listen-only) and records each
stream that passes through. Stream packets are grouped by sender and stream id; a stream closes on its end bit (after a
0.3 s grace for trailers), after 2 s of silence, or when the sender starts a new stream. Each closed stream is written
to the store as one recording: every packet as received, the codec payload, the [report](../../reference/report.md)
and a card. Layout: [recording format](../../reference/recording-format.md). Commands: [CLI](../../reference/cli.md).

Ctrl-C or SIGTERM writes any stream still open (its `ended_by` is `stopped`, or `end_bit` if it had ended), sends
`DISC` and exits 0. If the reflector refuses the link, capture exits 2 with the reason.

## Source filter

`--only-sources N0CALL,AB1CD` (or `capture.only_sources` in the config) keeps only streams whose source callsign is in
the list; others are assembled and dropped, never written. Empty means keep everything. A stream whose source is the
operator's own callsign is marked `self`.

## Other people's data

A reflector module carries other operators' transmissions. Recordings hold their callsigns, any text they send and,
once decoded, their voices. Keep recordings on your own machine, use `--only-sources` when you only need your own
streams, and do not publish recordings of others. The repository never holds real recordings.

## Import

`m17bench import <file|dir>` brings older `.m17s` captures into the store. They have no arrival times, so their
timing is `synthetic` and the report's `timing` is `null`; frame and verdict analysis is the same as for live captures.
