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

## Send a test stream

Read [on the air](on-air.md) first: this transmits on the module, to everyone listening. With your callsign set and
the daemon running with one link:

```bash
uv run m17bench arm --minutes 10                  # links relink in talk mode (CONN)
uv run m17bench send builtin:tone --wait          # sends about 3 s of tone and prints what was sent
uv run m17bench recordings ls                     # your own recording is there, marked as sent by the bench
uv run m17bench disarm
```

A refusal exits 3 and names its reason (`disarmed`, `module_busy`, `too_soon`, ...); a reflector off your LAN needs
`m17bench arm --public-ok <host>` first. See [transmit](../features/transmit/README.md).

## Use it from your phone

Give the daemon this computer's address on your home network (find it with `ip -brief addr`); it refuses every
interface and public addresses:

```bash
uv run m17bench serve --lan 192.168.1.20      # HTTPS by default on a LAN address
```

The phone has to trust the bench's own CA once. Copy it over (or download it later from the web view):

```bash
uv run m17bench tls ca -o m17bench-ca.crt --der   # Android takes the .crt; prints the SHA-256 fingerprint
```

On Android: Settings, Security, Encryption and credentials, Install a certificate, CA certificate; compare the
fingerprint it shows with the one printed here. Then pair:

```bash
uv run m17bench pair                          # scan the QR code with the phone
```

The phone stays paired until you run `m17bench token --rotate`. More in [LAN access](../features/lan-access/README.md).

## Drive it from a script or an agent

Every command takes `--json` and answers with an exit code; the daemon's HTTP API takes a Bearer token on loopback and
the LAN. See [driving the bench from an agent](agents.md) for a worked send, receive and compare loop.
