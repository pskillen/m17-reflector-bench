# Quick start

## Install from a checkout

```bash
uv sync
uv run m17bench --version
```

## Set your callsign

The link uses your callsign with a one-letter suffix (`N0CALL  B`). Pass `--callsign` each time, or put it in
`~/.config/m17-reflector-bench/config.json`:

```json
{"operator_callsign": "N0CALL"}
```

## Capture

Pick your own reflector, or a module you know is quiet, and run:

```bash
uv run m17bench capture --host <reflector> --module <module>
```

Each stream prints one line as it ends. Press Ctrl-C to stop; the link disconnects cleanly. Recordings hold other
operators' callsigns and voices: see [capture](../features/capture/README.md).

## Look at what you recorded

```bash
uv run m17bench recordings ls
uv run m17bench report <id>
```

`report` exits 1 when the stream was not whole.

## Run the daemon

`capture` holds one link in the foreground. The daemon holds every link you configure, records them, and answers the
CLI (and later the web view):

```bash
uv run m17bench serve                                        # leave it running
uv run m17bench link add --host <reflector> --module <module> # in another terminal; saved to the config
uv run m17bench status
uv run m17bench watch                                        # one JSON event per line; Ctrl-C to stop
```

`m17bench wait --stream --from <your call>` waits for your next transmission and prints its report. Add `--json` to any of these for machine-readable output; see the
[CLI reference](../reference/cli.md).
