# Daemon

**Status:** shipped: `m17bench serve` runs every configured link in one process, records their streams and serves
the [HTTP API](../../reference/api.md) on `127.0.0.1` (or one LAN address, see [LAN access](../lan-access/README.md)); the CLI controls it (`status`, `link`, `capture on|off`,
`wait`, `watch`, see [CLI](../../reference/cli.md#daemon-or-store)) and it applies
[retention](../capture/README.md#retention) at start and hourly. It also serves the [web view](../web/README.md).

## One process owns every socket

`m17bench serve` is the one process that holds the reflector links. Each link in the config's `links` list gets a
runtime: a listen-only [client link](../client-link/README.md), the stream assembler of [capture](../capture/README.md)
and a 200 ms tick that closes streams on time. Enabled links start with the daemon; the API starts, stops, adds,
changes and removes them, and saves every change back to the config file (written atomically, mode 0600). The
foreground `m17bench capture` runs the same runtime for one link without the daemon.

Links send only `LSTN`, `CONN`, `PONG` and `DISC`. The daemon also holds the [transmit guard](../transmit/README.md)
(`Daemon.guard`): while it is armed every running link is in talk mode (`CONN`), and disarmed they listen again. The
guard is the only way a stream leaves the bench, and arming is never stored, so every start of the daemon is
disarmed. `Daemon.start_send` runs [sends](../transmit/README.md#sending) through the guard, one at a time.

## Capture on and off

Each link has `capture` (default on). With it on, every stream that closes is written to the recording store, subject
to `capture.only_sources`. With it off, streams are still assembled and announced on the event stream
(`stream_open`, `stream_progress`, `stream_close` with `recorded: false`) but nothing is written. Change it with
`PUT /api/links/{id}/capture`, or `m17bench capture on|off [--link ID]`.

## Where state lives

| What | Where |
| ---- | ----- |
| Links, callsign, HTTP port | the config file (`~/.config/m17-reflector-bench/config.json` or `--config`) |
| Recordings | `<data>/recordings/` ([recording format](../../reference/recording-format.md)) |
| The API token | `<data>/secret`, mode 0600, made on first start |
| The running daemon | `<data>/daemon.json`: `pid`, `host`, `port`, `tls`, `ca` (the CA path over HTTPS, else null), `started_utc`, mode 0600; removed on exit |
| HTTPS certificates | `<data>/tls/` ([LAN access](../lan-access/README.md#https)) |
| Arming | nowhere: memory only. `tx.public_ok` hosts added by `arm --public-ok` are saved to the config |

`serve` refuses to start while `daemon.json` names a live process; delete the file if that process is not m17bench.
SIGINT and SIGTERM stop the daemon cleanly: a stream being sent ends with its end-bit packet (within 2 s, else it is
cut), event streams end, each link sends `DISC`, streams still open are written,
and `daemon.json` is removed.

## Access

The API answers on `127.0.0.1`, or on the one address given with `serve --lan` ([LAN access](../lan-access/README.md)), and only to requests that carry the token: `Authorization: Bearer <token>` for
scripts, or a browser cookie set by opening the pairing link from `m17bench pair` (`serve` prints it too, on a terminal). See [API](../../reference/api.md#auth).
