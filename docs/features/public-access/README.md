# Public URL behind a reverse proxy

**Status:** shipped, off by default; the web view's public address behind Cloudflare Access and a reverse proxy;
arming and sending from it only with `http.public_allow_transmit`.

The rule stays: keep the bench off the internet. This is the one exception, for an owner who already publishes local
tools behind a login: **Cloudflare Access**, then `cloudflared`, then a reverse proxy (nginx) on the same computer.
The bench cannot check that Access is there. Without a login in front, do not set it up.

The daemon still listens only on loopback or a private address ([LAN access](../lan-access/README.md)); the proxy is
what reaches it. Through the public URL only a paired browser gets in (the `m17bench` cookie); the agent token
(`Authorization: Bearer`) works on loopback and the LAN only.

## Config

```json
{"http": {"bind": "127.0.0.1", "port": 9703, "tls": "auto",
          "public_url": "https://tools.example.net/m17/", "public_allow_transmit": false}}
```

| Key | Meaning |
| --- | ------- |
| `http.public_url` | The published URL: `https`, a DNS name with a dot (never an address or `localhost`), an optional port and base path; no query, fragment or user. Unset (the default): only the listen address, `localhost` and `127.0.0.1` are accepted |
| `http.public_allow_transmit` | `true` lets requests from the public URL arm and send. Default `false` |

Both are read when `serve` starts. `serve` prints the public URL and whether sending from it is refused or `ALLOWED`.

## What the proxy must do

- **Strip the base path:** `/m17/api/status` reaches the bench as `/api/status`.
- **Send the public name as `Host`** (`Host: tools.example.net`). Any other name is 400 `Invalid Host`.
- Pass websocket upgrades, and do not buffer the event stream (the bench sends `X-Accel-Buffering: no`).
- Leave `X-Forwarded-Proto` and the `Cf-*` headers in place (see below).

```nginx
location /m17/ {
    proxy_pass http://127.0.0.1:9703/;      # the trailing slash strips /m17/
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-Proto https;
    proxy_http_version 1.1;
    proxy_set_header Upgrade $http_upgrade;
    proxy_set_header Connection $connection_upgrade;   # from a map on $http_upgrade
}
```

## What changes on the public URL

A request is **public** when its `Host` is the public name (with `:443` or none, when the URL names no port), or when
a public URL is set and the request carries any proxy header (`Forwarded`, `X-Forwarded-For`, `-Host` or `-Proto`,
`X-Real-IP`, `Cf-Connecting-IP`, `Cf-Ray`). The second test covers a proxy that forgets to set `Host`, whose requests
would otherwise look local. A proxy that sets neither cannot be told from a local script. Without `http.public_url`,
proxy headers change nothing.

Every public request:

- **Pairs only at the base.** The pairing link is `https://tools.example.net/m17/?t=<token>`, which reaches the bench as
  `GET /?t=...`. It sets the `m17bench` cookie (HttpOnly, SameSite=Strict, `Secure`, `Path=/m17/`) and refreshes to
  `https://tools.example.net/m17/`. `?t=` on any other path is 403 `public_route`.
- **Uses the cookie only.** Any `Authorization` header is 403
  `{"error": "the agent token works on loopback and the LAN only, not through the public URL", "refusal": "public_bearer"}`,
  even with the right token. Without the cookie it is 401 `Not paired`.
- **Carries the public `Origin`** (`https://tools.example.net`) on every write, every websocket and `GET /api/events`,
  or 403 `Origin must match Host`.
- **Reaches only the web view's routes**, listed in `PUBLIC_ROUTES` (`server/auth.py`), each of kind `static` (the
  page and its assets, no cookie needed), `web` or `transmit`. Anything else, reads included (`GET /api/openapi.json`, a trailing slash, `HEAD`), is 403
  `{"error": "not available through the public URL", "refusal": "public_route"}`.
- Gets redirects the API makes on the public URL, base path included.

The pairing links (`m17bench pair`, `GET /api/pair` and `/api/pair.svg`, the line `serve` prints) are the public URL's,
whoever asks. `m17bench pair --local` gives the listen address's link.

## Arming and sending from the public URL

Off unless `http.public_allow_transmit` is `true`. Then a public request is refused with 403
`{"error": "arming and sending are off for the public URL (http.public_allow_transmit)", "refusal": "public_transmit"}`
for:

| Kind | Routes |
| ---- | ------ |
| `transmit` | `POST /api/tx/arm`, `POST /api/sends` |
| `web`, checked by the route | `PUT /api/echo` with anything but exactly `{"enabled": false}` (turning echo on, or changing what it would replay); while armed or sending, adding, changing or starting a link, or turning capture on for an enabled link that is down (stopping and removing still work) |

Everything else of kind `web` stays open: status, links, capture, recordings, clips (listing, uploading, making one
from a recording and the preview: none of them sends), pairing, the CA download, the event stream, `POST /api/tx/disarm` and `/api/tx/stop`, turning echo off, and `POST /api/token/rotate`.

`GET /api/status` answers `"access": {"public": bool, "transmit": bool}` for the asking request; `transmit` is false
only for a public request without `public_allow_transmit`. The web view greys out Arm and Send from it.

**Settings are not limited to loopback.** The web view on the public URL can change the operator callsign, the link
suffix, the capture settings and the transmit limits (`tx.arm_minutes`, `tx.max_stream_s`) even when sending from it is
off; that is deliberate, so the owner has few remote limits. `PUT /api/settings` is refused (409) while sending is armed
or a stream is going out, wherever it comes from. The listener, the public URL and the other `http` keys cannot be
changed over HTTP. After `POST /api/token/rotate` from the public URL, this browser must pair again, which needs
`m17bench pair` on the bench machine (the web view says so in the confirm text).

Arming on the computer itself works as before, and a send or echo started there is not affected by public requests,
except that they can stop it.

## Limits

- **Other tools on the same hostname are the same origin to a browser.** A script in a page under another path can
  call `/m17/api/...` with the paired cookie, whatever the cookie's path. With sending refused it still can read,
  delete recordings and change links; with `public_allow_transmit` it could transmit. Leave that off unless you trust
  every tool on the hostname.
- The pairing link carries the token in its query, so the proxy's and Cloudflare's request logs may record it. Rotate
  it (`m17bench token --rotate`) if those logs are not yours alone.

## The web view

The [web view](../web/README.md) is what the public URL is for. Open the pairing link once
(`https://tools.example.net/m17/?t=<token>`, from `m17bench pair`); from then on `https://tools.example.net/m17/` opens
it. The page and its files (`GET /`, `GET /assets/...`, kind `static`) need no cookie: after Cloudflare Access's
login, the browser comes back from another site, and a SameSite=Strict cookie is not sent on that first load. What the
page then reads does need it.

The page uses relative URLs only, so it works under any base path. Its live feed is the websocket `api/ws` (kind
`web`), which carries the public `Origin` like any websocket. `GET /api/events` stays on the allow-list for scripts
that set `Origin`, but a browser's `EventSource` sends none, so from a browser on the public URL it is refused by the
Origin rule; the page never uses it. Arm and Send stay greyed out unless `access.transmit` is true; Stop and Disarm
always work.

## Decisions

- **The public URL serves the web view and nothing else.** It uses a session cookie, set once by the pairing link
  (`m17bench pair`); there is no Bearer token and no `?t=` except on that link. Writes and the websocket must carry the
  matching `Origin`, and an explicit allow-list of routes decides what is reachable at all.
- **Arming and sending from it are off unless `http.public_allow_transmit` is set** (default off). Stop, Disarm and
  turning echo off always work.
- **The agent API (Bearer token) is for loopback and the LAN.** Scripts and the CLI use it there, never through the
  public URL.

Why: the owner is the only user, already sits behind their own access gateway, and wants the full web view from a
phone without putting the agent API on the internet.
