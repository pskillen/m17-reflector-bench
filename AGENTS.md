# Agent guide: M17 reflector bench

`m17bench` is a bench tool for M17 reflectors: it connects to a reflector module as a client, watches and records the
streams that pass through it, and reports what it saw. Later releases add a guarded test-transmit path and a web
view. It is a Python package with a CLI and, later, a local daemon.

## Layout

| Path                        | Role                                                                             |
| --------------------------- | -------------------------------------------------------------------------------- |
| `src/m17bench/protocol/`    | Pure packet parsing and building (CRC, addresses, LSD, stream/control packets)    |
| `src/m17bench/links/`       | Reflector client links (UDP sockets, keep-alive)                                 |
| `src/m17bench/streams/`     | Stream assembly and reports                                                      |
| `src/m17bench/store/`       | Recordings and captures on disk                                                  |
| `src/m17bench/codec/`       | Voice codec adapters                                                             |
| `src/m17bench/tx/`          | The guarded transmit path (`tx/guard.py`)                                        |
| `src/m17bench/server/`      | Local daemon and HTTP API                                                        |
| `src/m17bench/cli/`         | Command line; one module per command group, each exposing `register(subparsers)` |
| `web/`                      | Browser UI                                                                       |
| `tests/`                    | Tests; `tests/protocol/` mirrors the package                                     |
| `docs/`                     | `docs/features/` (behaviour), `docs/reference/` (facts, formats, CLI), `docs/guide/` |

Not every directory exists yet; each arrives with the step that needs it.

## Hard rules

1. **Clean room.** Never open the source of mrefd, M17Gateway, urfd, xlxd, OpenRTX, dm32-m17, Codec 2 or any other
   reflector, gateway or codec, on disk or online. Protocol facts come only from the public M17 documents (Part I air
   interface, Part II internet interface) and are cited in
   [docs/reference/protocol-sources.md](docs/reference/protocol-sources.md). Write our own words; copy no spec text.
2. **No network in tests.** Tests never reach a public host or DNS, and never use a real callsign: fixtures use
   made-up calls such as `N0CALL` and `AB1CD`.
3. **One transmit path.** Every transmission goes through `tx/guard.py`. Nothing else may write a stream (`M17 `) or
   packet-mode (`M17P`) datagram to a socket.
4. **No real captures in the repo.** Recordings and captures that carry real callsigns are never committed.
5. **Heavy jobs through `jobq`** where it is installed (`uv sync`, pytest, `scripts/check.sh`).
6. **Base-path-safe URLs in the web view.** The bench may be published under a path
   ([public URL](docs/features/public-access/README.md)): pages, assets, `fetch`, `EventSource` and websockets use
   relative URLs, never ones starting with `/`.
7. **Nothing new transmits from the public URL.** A new write route is refused there until it is listed in
   `server/auth.py` on purpose; list it only if it cannot lead to a transmission. A websocket that takes commands must
   check `m17bench_restricted` itself.

## Working

- Setup: `uv sync --extra dev`. Checks: `scripts/check.sh` (ruff lint, ruff format check, pytest without `e2e`).
- Conventional commits, one logical change each.
- Docs ship with behaviour: update `docs/features/` or `docs/reference/` in the same change.
