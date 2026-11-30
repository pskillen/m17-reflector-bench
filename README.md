# M17 reflector bench

`m17bench` is a bench tool for M17 reflectors. It links to a reflector module as an ordinary client, watches and
records the voice and data streams that pass through, and reports on what it saw, so reflector operators and
developers can check how a reflector behaves.

**Status:** 0.1.0, the first release ([changelog](CHANGELOG.md)). Capture: done (foreground capture, the daemon and
its API, LAN access with HTTPS and phone pairing). Test transmit: guarded sending of clips (`m17bench arm`, `m17bench
send`). Delayed echo: done, off by default. Compare: streams frame by frame and the decoder check. The web view: Live,
Library, Recording, Send, Echo, Settings and Compare.

## Install

Releases are on GitHub, not PyPI: install the wheel from a release with `uv tool install <wheel URL>` or `pipx`; see
[install](docs/guide/install.md). From a checkout:

```bash
uv sync
uv run m17bench --version
```

## Quick start

```bash
uv run m17bench capture --host <reflector> --module <module> --callsign <your call>
uv run m17bench recordings ls
uv run m17bench report <id>
```

Decoding needs c2fx's CLI (`make build/c2fx_enc build/c2fx_dec` in a [c2fx](https://github.com/pskillen/c2fx)
checkout, then set `codec.c2fx_cli`) or a system libcodec2; `uv run m17bench decoders` shows what was found. See
[codecs](docs/features/codecs/README.md).

`uv run m17bench serve` runs the daemon for every configured link; `serve --lan <address>` and `m17bench pair` open
it to a phone on the LAN, over HTTPS with the bench's own CA (see [LAN access](docs/features/lan-access/README.md)).
Open the web view: `uv run m17bench serve`, then open the link `uv run m17bench pair` prints
([web view](docs/features/web/README.md)). With no config yet, set your callsign and add a link (reflector host,
port, module) on its Settings screen. Keep it off the internet; the only exception is the opt-in
[public URL behind Cloudflare Access](docs/features/public-access/README.md).

Sending a test stream: set `operator_callsign`, then `uv run m17bench arm` and `uv run m17bench send builtin:tone
--wait` with the daemon running; every send goes through the transmit guard and is kept as a self recording. Read
[on the air](docs/guide/on-air.md) first.

Use your own reflector or a module you know is quiet. More in the [quick start](docs/guide/quick-start.md) and the
[CLI reference](docs/reference/cli.md). Scripts and agents: see [driving the bench from an agent](docs/guide/agents.md).

## Protocol sources

The packet handling rests only on the public M17 documents; see
[docs/reference/protocol-sources.md](docs/reference/protocol-sources.md).

## Licence

MIT; see [LICENSE](LICENSE). This project is not affiliated with the M17 Project.
