# HTTP API

`m17bench serve` serves this API on `http://127.0.0.1:<port>` (default port 8770, from `http.port` in the config or
`--port`), or on `https://<LAN address>:<port>` with `--lan` ([LAN access](../features/lan-access/README.md)). The machine-readable contract is `GET /api/openapi.json` (OpenAPI 3); this page says the same in words.
Route paths and JSON field names are public from this release on. Behaviour: [daemon](../features/daemon/README.md).

## Auth

Every request is checked in this order:

1. **Host.** The `Host` header must be exactly the listen address (`[...]` for IPv6), `127.0.0.1` or `localhost`, with
   the listening port or no port; otherwise 400
   `Invalid Host`. This stops DNS-rebinding pages. With `http.public_url` set, its host name is accepted too (with
   `:443` or no port when the URL names none).
2. **Pairing.** `GET <any path>?t=<token>` with the right token answers a small page that sets the `m17bench` cookie
   (HttpOnly, SameSite=Strict, an HMAC of the token, never the token itself) and redirects to the same path without
   `t`. A wrong token is 401.
3. **Bearer.** `Authorization: Bearer <token>` is accepted for scripts; the token is the one line in `<data>/secret`.
4. **The page.** `GET /` and `GET /assets/...` (the [web view](#the-web-view-and-the-live-socket)) need nothing more:
   they hold no data.
5. **Cookie.** Otherwise the `m17bench` cookie must match, or 401 `Not paired`. With the cookie, every write (`POST`, `PUT`,
   `PATCH`, `DELETE`) and every WebSocket must carry an `Origin` equal to `http://<Host>` or `https://<Host>`, or 403.

A request through the [public URL](../features/public-access/README.md) (its Host is the public name, or a public URL
is set and it carries a proxy header) is the web view's, with these differences:

- Pairing works only on `GET /?t=...`; elsewhere `?t=` is 403 `public_route`. The redirect goes to the public URL
  (base path included) and the cookie is `Secure` with the base path as its `Path` (`/m17/`).
- Any `Authorization` header is 403 `"refusal": "public_bearer"`: the agent token works on loopback and the LAN only.
- The `Origin` must be the public URL's own on writes, WebSockets and `GET /api/events`.
- Only the routes in `PUBLIC_ROUTES` (`server/auth.py`) are served (the page and its assets without a cookie); anything
  else is 403
  `{"error": "not available through the public URL", "refusal": "public_route"}`.
- Unless `http.public_allow_transmit`, arming and sending (and the echo and link changes that could lead to a send) are
  403 `{"error": "arming and sending are off for the public URL (http.public_allow_transmit)",
  "refusal": "public_transmit"}`.

These refusals come after the cookie check, so an unpaired request still gets 401.

That is `http.auth` `"token"`, the default. With `"cloudflare"` a public request needs a valid `Cf-Access-Jwt-Assertion`
(Cloudflare Access's signed token) instead of the cookie, on every route the page included: missing or bad is 401
`{"error": "Sign in through Cloudflare Access: this request has no valid Cloudflare Access token", "auth":
"cloudflare"}`, and keys that cannot be fetched are 503 `{"error": "could not fetch Cloudflare Access keys"}`. With
`"off"` a public request needs nothing. In both, `?t=` on the public URL is 403 `public_bearer`, and the cookie is not
accepted there. Local requests and every other rule above are the same in every mode
([sign-in modes](../features/public-access/README.md#sign-in-modes)). The pairing cookie carries `Max-Age`
(`http.cookie_days`, default 365 days).

CORS preflights are refused (403). Every response carries `Referrer-Policy: no-referrer`, `X-Frame-Options: DENY`,
`X-Content-Type-Options: nosniff` and a `default-src 'self'` Content-Security-Policy whose `script-src` adds the
SHA-256 of the page's inline import map (`'sha256-...'`, read from `web/index.html` once when the daemon starts). An
unreadable secret answers 503.

```bash
curl -H "Authorization: Bearer $(cat ~/.local/share/m17-reflector-bench/secret)" http://127.0.0.1:8770/api/status
```

## Errors

Errors are JSON `{"error": "<plain words>"}`: 400 for a bad request (a body or query that does not validate, an
unknown field, a link field that cannot change), 401/403 as above, 404 for an unknown link, recording (`no such recording`, without echoing the id), file or route,
409 for a link id already taken or a link that cannot start (no operator callsign), 503 for an unreadable secret.
A transmit refusal is 409 with the refusal code as well: `{"error": "<plain words>", "refusal": "<code>"}`, the code
one of `no_callsign`, `bad_callsign`, `disarmed`, `public_unacknowledged`, `module_busy`, `too_long`, `too_soon`,
`duty_limit`, `busy_sending`, `link_not_ready` or `bad_packet` ([transmit](../features/transmit/README.md#interlocks)). An
unexpected failure is 500 `internal error` with the detail only in the daemon's log.

## Routes

| Route | Does |
| ----- | ---- |
| `GET /api/status` | `version`, `operator_callsign`, `started_utc`, `links` (as below), `decoders` (`name`, `found`, `version`, `path`, `why_not`), `recordings` (count), `tx` (the tx state, below), `echo` (the echo state, below), `access` (`{"public", "transmit", "auth"}` for the asking request: whether it came through the public URL, whether it may arm and send, and `http.auth`: `token`, `cloudflare` or `off`) |
| `GET /api/links` | Every configured link (below) |
| `POST /api/links` | Add a link: `{"id"?, "kind": "client", "host", "port": 17000, "module", "capture": true, "enabled": true, "lstn_fallback": true}`. `id` defaults to `<host>-<module>` in lower case; 201 with the link. An enabled link starts at once |
| `PUT /api/links/{id}` | Change `module`, `capture`, `enabled` or `lstn_fallback` (any other field is 400). A new module or fallback setting relinks a running link; `enabled: false` stops the link, `true` starts it |
| `DELETE /api/links/{id}` | Stop and remove the link; 204 |
| `POST /api/links/{id}/up` · `/down` | Start or stop the link now, without changing `enabled` in the config |
| `PUT /api/links/{id}/capture` | `{"on": bool}`: write streams or only announce them; saved as the link's `capture` |
| `GET /api/recordings` | `?since=<ISO UTC prefix>&src=<CALL>&issues=<bool>&link=<link id>&ours=<bool>&label=<text>&limit=<1..500, default 100>&offset=<n>` → `{"total", "offset", "limit", "recordings": [card, ...]}`, newest first. `ours=true` keeps what this bench sent (`sent_by` set), `false` the rest; `label` keeps cards whose label or a tag contains it, ignoring case. Each listed card also carries `counts` (as on `stream_close`) from its report |
| `GET /api/recordings/{id}` | `{"card", "report"}` |
| `GET /api/recordings/{id}/report` | The [report](report.md) alone (schema 1) |
| `GET /api/recordings/{id}/frames` | Every received packet, in arrival order, rebuilt from `packets.ndjson`: `{"frames": [{"index", "fn", "cls", "slot", "missing", "t_ms", "payload", "lsd_change", "lsd_change_illegal"}], "lsd": [{"index", "dst", "src", "type", "meta"}]}`. `cls` and `slot` are the [report](report.md)'s classes (`slot` null for trailers, auth and sig), `missing` the frame numbers a gap skipped, `t_ms` the arrival after the first packet (0.1 ms), `payload` the 16 bytes in hex; `lsd` is the first LSD and each change (`type` decoded as in the report, `meta` with its `kind`, `hex` and any `text`). 404 for an unknown id |
| `GET /api/recordings/{id}/files/{name}` | One file of the recording: `.wav` (`audio/wav`), `.json`, `.ndjson`, `.c2` (`application/octet-stream`). Any other name, a path, or a file that is not there is 404 |
| `PATCH /api/recordings/{id}` | `{"label"?, "notes"?, "tags"?}`; an empty string clears a field. Answers the new card |
| `DELETE /api/recordings/{id}` | Delete the recording; 204 |
| `POST /api/recordings/prune` | `{"dry_run"?: false}`: apply the config's [retention](../features/capture/README.md#retention) now → `{"removed": [id, ...], "dry_run"}`; each removal is announced as `recording_deleted` |
| `GET /api/clips` | `{"clips": [card, ...]}`: the built-ins first (stored yet or not), then stored [clips](../features/clips/README.md), newest first. A card is `id`, `name`, `kind` (`wav`, `c2`, `payload`, `recording`, `builtin`), `source`, `frames`, `duration_s`, `added_utc`, `encoder`, `normalised`, `gaps` |
| `POST /api/clips?name=FILE` | Store an uploaded clip: the raw file is the body (`application/octet-stream`, no multipart); `name`'s suffix picks `.wav`, `.c2` or `.bin` and its stem names the clip. 201 with the card (an existing clip with the same payloads is answered as it is). Over 20 MB is 413, checked while reading; a bad file, another suffix, or a WAV with no encoder is 400 |
| `POST /api/clips/from-recording` | `{"recording", "gaps"?: "skip"\|"silence"}`: a clip of the recording's voice payloads; 201 with the card. Unknown recording 404, a bad `gaps` or a recording with no voice 400 |
| `GET /api/clips/{clip}/preview.wav` | `?decoder=NAME` optional: the clip (`builtin:NAME`, `rec:ID`, an id or 8+ digit prefix) decoded by the first decoder found (or the one named) as `audio/wav`, 8 kHz mono. Unknown clip 404; no decoder (or not the one named) 409 |
| `POST /api/compare` | `{"a", "b"?, "align"?: "fn"\|"auto", "include_trailers"?: false, "decoders"?: false, "payloads"?: false}`: compare two sides frame by frame and/or run the [decoder check](../features/codecs/README.md#decoder-check) on `a`. A side is a recording id (or `rec:ID`), `builtin:NAME` or a clip id (8+ digits), never a path. Give `b`, `decoders: true` or both (neither is 400). Answers `{"frames"?, "decoders"?}`: `frames` is the [compare](report.md#compare) result (with `payloads`, each frame also carries `a` and `b`, its two payloads in hex or `null`), `decoders` the decoder block, each only when asked. An unknown side (or a path) is 404, fewer than two decoders 409, a decoder failing 503. Sends nothing |
| `POST /api/tx/arm` | `{"minutes"?, "public_ok"?: [host, ...]}`: arm sending for `minutes` (1-240, default `tx.arm_minutes`; out of range is 400); `public_ok` hosts are added to `tx.public_ok` and saved. Answers the tx state; links relink in talk mode. No usable operator callsign: 409 `no_callsign` / `bad_callsign` |
| `POST /api/tx/disarm` | Disarm now; links go back to listening. Answers the tx state |
| `POST /api/tx/stop` | End the stream being sent within one frame (or cancel a send still waiting for a quiet module, which sends nothing), and any passes of its send still to come (sending stays armed). Answers the tx state |
| `POST /api/sends` | `{"clip", "link"?, "dst"?, "repeat"?: 1, "gap_s"?, "meta_text"?, "callsign"?}`: start a [send](../features/transmit/README.md#sending). `clip` is `builtin:NAME`, `rec:ID` or a clip id (8+ digits); `link` defaults to the only link (else 400); `repeat` is 1-10; `gap_s` defaults to and may not be below the 5 s spacing (409 `too_soon`). 202 with the `send_started` body. An unknown clip or a bad `dst`, `meta_text` (over 52 bytes) or `repeat` is 400, an unknown link 404; a refusal by the guard now (`disarmed`, `too_long`, `busy_sending`, ...) is 409 and nothing is sent. Later refusals (`module_busy`, `link_not_ready`) come in `send_finished` |
| `PUT /api/echo` | `{"enabled"?, "delay_s"?, "sources"?, "max_s"?, "target"?, "meta"?}`: turn [delayed echo](../features/echo/README.md) on or off and change its settings; only the fields given change, and everything but `enabled` is saved to the config's `echo` block. Answers the echo state. A bad value (`delay_s` outside 0.5-60, `sources` with `*`, `max_s` over `tx.max_stream_s`, `meta` not `text`/`keep`, an unknown `target` link, an unknown field) is 400 and changes nothing |
| `GET /api/settings` | The settings: `operator_callsign`, `link_suffix`, `capture` (`only_sources`, `retention_days`, `max_gb`), `tx` (`arm_minutes`, `max_stream_s`, `public_ok`), and, read-only, `limits` (the fixed transmit limits: `spacing_s`, `duty_fraction`, `duty_window_s`, `max_per_hour`, `busy_quiet_s`, `busy_wait_s`) and `http` (the listener as it runs: `bind`, `port`, `tls`, `public_url`, `public_allow_transmit`, `auth`); `notes` is `[]` |
| `PUT /api/settings` | `{"operator_callsign"?, "link_suffix"?, "capture"?: {"only_sources"?, "retention_days"?, "max_gb"?}, "tx"?: {"arm_minutes"?, "max_stream_s"?}}`: change the settings by the config file's rules and save them; only the fields given change (`null` clears `retention_days` or `max_gb`). Answers the settings, with `notes` saying what else changed: a lowered `tx.max_stream_s` lowers an `echo.max_s` above it. A new callsign or suffix relinks every running link (`DISC`, then a new link under the new link callsign) and starts an enabled link that could not link for want of a usable callsign. While sending is armed or a stream is going out it is 409 `disarm first: ...`. A callsign a reflector would not accept, a suffix that is not one M17 character, a callsign too long to take the suffix, `arm_minutes` outside 1-240, `max_stream_s` outside 1-120, a negative or non-number capture limit, an empty source, or any other field (`tx.public_ok`, `http`, `echo`) is 400 and changes nothing |
| `GET /api/events` | Server-Sent Events, below |
| `POST /api/token/rotate` | Write a new token; 204. Every cookie and Bearer token from the old one gets 401 from then on |
| `GET /api/pair` | `{"url"}`: the pairing link for `http.public_url` when set, else for the listen address (`https://` when serving HTTPS) |
| `GET /api/pair.svg` | That link as a QR code, `image/svg+xml` |
| `GET /api/tls` | `{"on", "fingerprint", "not_after"}`: whether this daemon serves HTTPS, and its CA's SHA-256 fingerprint (colon-separated) and expiry |
| `GET /api/tls/ca.pem` · `/api/tls/ca.crt` | The CA certificate as an attachment, PEM or DER (never a key); 404 when not serving HTTPS |

Cards and the recording folder are described in [recording format](recording-format.md).

A **link** is its config fields (`id`, `kind`, `host`, `port`, `module`, `capture`, `enabled`, `lstn_fallback`) plus `running`,
`state` (`idle`, `linking`, `linked`, `relinking`, `refused`, `stopped`), `last_packet_age_s` (seconds since anything
came from the reflector, or `null`), `status` (the live link: `mode`
`listen`/`conn-fallback`/`talk`, `callsign`, `designation`, `relinks`, `last_packet_mono_ns`, `refused_reason`,
`peer_address` (the reflector's resolved address), `fallback_reason` (why a `conn-fallback` link is not
listen-only, else `null`), `off_lan` (whether the resolved address is outside the LAN, so sending there needs the
host in `tx.public_ok`; `null` until resolved); `null` when not running), `error` (why it could not start) and `active_streams` (`stream`, `sid`, `src`, `dst`, `frames`,
`missing`).

The **tx state** is `state` (`disarmed`, `armed`, `waiting_for_module`, `transmitting`, `cooling_down`), `armed`,
`armed_until_utc`, `remaining_s`, `callsign` (the operator callsign when valid, else `null`), `current` (the stream
being sent: `id`, `link_id`, `module`, `callsign`, `sid`, `max_frames`, `sent`, `stopping`; else `null`), `limits`
(`arm_minutes`, `max_stream_s`, `spacing_s`, `duty_fraction`, `duty_window_s`, `max_per_hour`, `busy_quiet_s`,
`busy_wait_s`), `public_ok` and `recent` (the last ten sends, newest first: the `send_started` fields plus `outcome`,
`refusal`, `error`, `recordings`, `started_utc`, `finished_utc`). See [transmit](../features/transmit/README.md).

The **echo state** is `enabled` (never saved; off at every start), `delay_s`, `sources`, `max_s`, `target`, `meta`,
`state` (`idle`, `waiting`, `replaying`), `pending` (`link`, `src`, `sid`, `frames`, `due_in_s`, or `null`) and `recent`
(the last ten `echo` outcome events, newest first). See [delayed echo](../features/echo/README.md).

## Events

`GET /api/events[?types=a,b]` is a `text/event-stream`. It opens with the comment `: subscribed`, then sends each
event as `event: <type>` and `data: <JSON>`, with a `: keepalive` comment every 15 s. Every event has `type` and `utc`.
An unknown type in `types` is 400. Each subscriber has a queue of 256 events; a client that falls behind loses the
oldest.

| Type | Fields |
| ---- | ------ |
| `link_status` | `link` and the link status fields above (`state`, `mode`, `host`, `port`, `module`, `callsign`, `designation`, `relinks`, `refused_reason`, ...) |
| `stream_open` | `link`, `stream` (a key unique while open), `sid`, `src`, `dst`, `module`, `capture` |
| `stream_progress` | `link`, `stream`, `frames`, `missing`, `classes`; at most 4 a second per stream. `classes` lists the packets that arrived since the last progress, in order, as `[fn, class]` with the frame number and its [report class](report.md) (`ok`, `gap`, `repeat`, `late`, `crc_fail`, ...), each frame number a gap skipped coming first as `[fn, "missing"]`. Packets after the last progress are not repeated at close |
| `stream_close` | `link`, `stream`, `sid`, `recorded`, `id` (only when recorded), `src`, `dst`, `frames`, `whole`, `ended_by`, `duration_s`, `counts` (`missing`, `repeats`, `conflicts`, `crc_fail`, `late` (out of order), `late_frames` (more than 60 ms late), from the report) |
| `recording_changed` | `id`, `card`: a new recording, or a label change. A self recording of what the bench sent comes only as this, never as `stream_close` |
| `recording_deleted` | `id` |
| `tx_state` | The tx state above: the keys of `Guard.state()` plus `recent`; sent on every change (arm, disarm, expiry, a send starting, stopping or ending) |
| `send_started` | `send`, `origin`, `link`, `module`, `src`, `dst`, `frames`, `duration_s`, `passes`, `clip` ([sending](../features/transmit/README.md#events)) |
| `send_finished` | `send`, `origin`, `outcome` (`done`, `stopped`, `refused`, `failed`), `refusal`, `error`, `recordings` |
| `echo` | `phase` (`skipped`, `waiting`, `replaced`, `dropped`, `replaying`, `sent`, `refused`, `stopped`, `failed`), `link`, `src`, `sid`, `reason` (when the phase has one), `send` (from `replaying` on), `delay_s` (on `waiting`) ([delayed echo](../features/echo/README.md#state-and-events)) |

## The web view and the live socket

| Route | Does |
| ----- | ---- |
| `GET /` | The [web view](../features/web/README.md)'s page, `Cache-Control: no-cache`. No cookie needed; `?t=` pairing works here as on any path |
| `GET /assets/{path}` | A file under `web/` (`M17BENCH_WEB_DIR`, else the installed `m17bench/web`, else the checkout's `web/`); no cookie needed. `index.html`, a directory, a path outside `web/` or a symbolic link is 404 |
| `GET /api/ws[?types=a,b]` | The read-only live socket, below |

None of these is in the OpenAPI document. Through the public URL the page and its assets are kind `static` (no
cookie), `/api/ws` kind `web`.

`/api/ws` is a websocket. It needs the cookie (or the Bearer token, locally) and an `Origin` matching the Host (the
public origin through the public URL), like every websocket. It sends JSON text messages:

- `{"type": "hello", "status": {...}}` first: the whole `GET /api/status` answer, `access` included.
- Then every daemon event as it happens, with the same fields as [the event stream](#events).
- `{"type": "keepalive"}` after 15 s without an event.

`?types=` filters like `GET /api/events`; an unknown type refuses the handshake (403). The socket takes no commands:
anything the page sends is read and dropped. When the daemon stops it closes with 1001. The web view uses it instead
of `GET /api/events` because a browser's `EventSource` sends no `Origin`, which the public URL needs.
