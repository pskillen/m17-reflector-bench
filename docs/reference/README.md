# Reference

Facts the code relies on, with their sources.

| Page | What it holds |
| ---- | ------------- |
| [architecture.md](architecture.md) | How the layers fit: protocol, links, streams, store, codec, the transmit guard, daemon, API and clients |
| [protocol-sources.md](protocol-sources.md) | The M17 protocol facts used, each cited to the public documents or our own observation |
| [report.md](report.md) | The per-stream report (schema 1), packet classes, verdict rule, codec frames and compare |
| [recording-format.md](recording-format.md) | Recording folders on disk, every file, the card fields, `.m17s` import |
| [cli.md](cli.md) | Commands, options, exit codes, `--json` and the config file |
| [api.md](api.md) | The daemon's HTTP API: auth, every route, errors, events (`/api/openapi.json` is the contract) |

Installing a release: [install](../guide/install.md). What changed in each release: [CHANGELOG.md](../../CHANGELOG.md).
