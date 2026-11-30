# Install

The bench is released on GitHub, not on PyPI. Each release carries a wheel and an sdist; it needs Python 3.12 or later.

## Decisions

- Releases are GitHub releases. `.github/workflows/release.yml` builds the wheel and the sdist and attaches them when
  a bare SemVer tag (`0.1.0`, `0.2.0-rc.1`) is pushed.
- The bench is not on PyPI yet, by choice.

## From a release

Pick the release on the project's GitHub releases page and copy the wheel's link
(`m17_reflector_bench-<version>-py3-none-any.whl`). Then, with [uv](https://docs.astral.sh/uv/):

```bash
uv tool install https://github.com/pskillen/m17-reflector-bench/releases/download/0.1.0/m17_reflector_bench-0.1.0-py3-none-any.whl
m17bench --version
```

or with pipx:

```bash
pipx install https://github.com/pskillen/m17-reflector-bench/releases/download/0.1.0/m17_reflector_bench-0.1.0-py3-none-any.whl
```

A downloaded wheel works the same way: `uv tool install ./m17_reflector_bench-0.1.0-py3-none-any.whl`. To upgrade,
install the newer wheel with `--force` (uv) or `pipx install --force`. The web view is inside the wheel; nothing else
is needed to serve it.

## A decoder, for audio

Capture, reports, sending and compare work without one, but WAVs, clip previews, WAV clips and the decoder check need
a Codec 2 decoder:

- **c2fx's tools:** in a [c2fx](https://github.com/pskillen/c2fx) checkout, `make build/c2fx_enc build/c2fx_dec`, then
  set `codec.c2fx_cli` in the config (or `M17BENCH_C2FX_CLI`) to its `build` folder. This is also the only encoder,
  for turning WAV files into clips.
- **libcodec2:** a system package (`libcodec2-1.2` on Debian and Ubuntu); found automatically.

`m17bench decoders` shows what was found. See [codecs](../features/codecs/README.md).

## From a checkout

For development, or the latest unreleased change:

```bash
uv sync
uv run m17bench --version
```

Then carry on with the [quick start](quick-start.md).
