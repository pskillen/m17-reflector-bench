# M17 reflector bench

`m17bench` is a bench tool for M17 reflectors. It links to a reflector module as an ordinary client, watches and
records the voice and data streams that pass through, and reports on what it saw, so reflector operators and
developers can check how a reflector behaves.

**Status:** pre-release: capture in progress.

## Install from a checkout

```bash
uv sync
uv run m17bench --version
```

## Protocol sources

The packet handling rests only on the public M17 documents; see
[docs/reference/protocol-sources.md](docs/reference/protocol-sources.md).

## Licence

MIT; see [LICENSE](LICENSE). This project is not affiliated with the M17 Project.
