# Architecture

How the pieces fit, as shipped. Each layer only calls the one before it; the transmit path is the narrowest part.

```mermaid
flowchart LR
    P[protocol<br/>parse and build] --> L[links<br/>client UDP]
    L --> S[streams<br/>assemble, analyse]
    S --> R[store<br/>recordings, clips]
    R --> C[codec<br/>adapters]
    R --> TX[tx<br/>sender, echo]
    TX --> G[guard<br/>the one stream write]
    G --> L
    L --> D[daemon]
    S --> D
    TX --> D
    D --> A[HTTP API and websocket]
    A --> CLI[CLI client]
    A --> W[web view]
```

## The layers

- **`protocol/`** is pure: parsing and building packets, CRC, addresses and the link status data (LSD). No sockets, no
  clock.
- **`links/`** is the reflector client, one UDP link per reflector module. While sending is disarmed it sends `LSTN`
  (listen only); `CONN` goes out only while sending is armed. Besides those it sends only `PONG` and `DISC`, all
  through one control-send method that refuses anything else.
- **`streams/`** groups received packets into streams (keyed by peer and stream id), classifies each packet and builds
  the [report](report.md). The assembler never reads a clock; time comes in with each datagram.
- **`store/`** writes each stream as a [recording](recording-format.md) (the packet log is the truth; the rest can be
  rebuilt) and keeps the [clips](../features/clips/README.md) that can be sent.
- **`codec/`** adapts Codec 2 decoders (c2fx's tools, libcodec2) and encoders to a small common interface; see
  [codecs](../features/codecs/README.md).
- **`tx/guard.py`** is the one transmit path. It holds the interlocks: a valid callsign, sending armed, a public
  reflector acknowledged, the module not busy, a length limit, spacing between streams, a duty limit, one sender at
  a time, and a link that is up. A request that fails gets a refusal code (`no_callsign`, `bad_callsign`, `disarmed`,
  `public_unacknowledged`, `module_busy`, `too_long`, `too_soon`, `duty_limit`, `busy_sending`, `link_not_ready`), and a packet that doesn't fit its permit is refused as `bad_packet`. Arming is never saved: every
  start is disarmed.
- **`tx/sender.py`** paces a clip's voice payloads at one packet per 40 ms and hands each to the guard; what it sent
  is stored as a recording of its own. **`tx/echo.py`** decides which heard streams to repeat and, after the delay,
  asks for an ordinary send, so echo meets every interlock too. Neither touches a socket.
- **`daemon.py`** owns the links, the recording store, the guard, the sender and echo, and the config. It turns link
  events into stream events and fans them out; it puts links in talk mode while armed and back to listening after.
- **`server/`** is the HTTP API and the live websocket (`/api/ws`) over the daemon, with the web view's static files.
  See the [API](api.md).
- **`cli/`** has the commands. Most are a client of the daemon's API (Bearer token); `capture` and the offline
  commands (`decode`, `compare`, `reanalyse`) work without one. The **web view** (`web/`) is served by the daemon and
  uses the same API through its cookie. See the [CLI](cli.md) and the [web view](../features/web/README.md).

## One transmit path

Only two places write to a socket: `tx/guard.py`, for stream datagrams, and `links/client.py`, for the four control
packets. `tests/test_one_transmit_path.py` walks the package's syntax tree and fails if a socket write, a new
connection or a raw socket appears anywhere else. Nothing else can send a stream (`M17 `) or packet-mode (`M17P`)
datagram.

## Who reaches the daemon

| From | Door | Gets |
| ---- | ---- | ---- |
| Loopback or the [LAN](../features/lan-access/README.md) | Bearer token (CLI, scripts) or the paired cookie (browser) | The whole API |
| The [public URL](../features/public-access/README.md), through a login gateway and proxy | Per `http.auth`: the paired cookie (`token`, default), a verified Cloudflare Access token (`cloudflare`) or nothing (`off`); never Bearer; a matching `Origin` | Only the routes on the web view's allow-list; arming and sending only if `http.public_allow_transmit` is on |

The listener itself stays on loopback or a private address; the proxy is what reaches it.
