# Public URL behind a reverse proxy

**Status:** shipped, opt-in and off by default: `http.public_url` lets the daemon answer to one published HTTPS URL.
Arming and sending are refused from there. There is no web view yet, so through that URL there is only the API.

The rule stays: keep the bench off the internet. This is the one exception, for an owner who already publishes local
tools behind a login: **Cloudflare Access**, then `cloudflared`, then a reverse proxy (nginx) on the same computer.
The bench cannot check that Access is there. Without a login in front, do not set it up.

The daemon still listens only on loopback or a private address ([LAN access](../lan-access/README.md)); the proxy is
what reaches it. The [token](../lan-access/README.md#the-token-and-pairing) is still required on every request.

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

- `Host` is the public name (with `:443` or none, when the URL names no port).
- The pairing redirect, and any redirect the API makes, goes to the public URL, base path included.
- The `mb` cookie is `Secure` and scoped to the base path (`Path=/m17`).
- A cookie-paired write or websocket must carry the public URL's own `Origin` (`https://tools.example.net`).
- The pairing links (`m17bench pair`, `GET /api/pair` and `/api/pair.svg`, the line `serve` prints) are the public
  URL's, whoever asks. `m17bench pair --local` gives the listen address's link.

## No transmitting from the public URL

Unless `http.public_allow_transmit` is `true`, a request is **restricted** when its `Host` is the public name, or when
it carries a proxy's header (`Forwarded`, `X-Forwarded-For`, `-Host` or `-Proto`, `X-Real-IP`, `Cf-Connecting-IP`,
`Cf-Ray`). The second test covers a proxy that forgets to set `Host`, whose requests would otherwise look local. A
proxy that sets neither cannot be told from a local script.

A restricted request can read everything and:

| Allowed | Refused (403, `"refusal": "public_host"`) |
| ------- | ------------------------------------------ |
| `POST /api/tx/disarm`, `/api/tx/stop`; `PUT /api/echo` with exactly `{"enabled": false}` | `POST /api/tx/arm`, `POST /api/sends`, any other `PUT /api/echo` (turning echo on, or changing what it would replay) |
| Capture on and off; labelling, deleting and pruning recordings; `POST /api/token/rotate` | Any write route not listed here, so a new route is refused until it is added on purpose |
| Adding, changing, removing, starting and stopping links while disarmed | While armed or sending: adding, changing or starting a link (stopping and removing still work) |

Arming on the computer itself works as before, and a send or echo started there is not affected by public requests,
except that they can stop it.

## Limits

- **Other tools on the same hostname are the same origin to a browser.** A script in a page under another path can
  call `/m17/api/...` with the paired cookie, whatever the cookie's path. With sending refused it still can read,
  delete recordings and change links; with `public_allow_transmit` it could transmit. Leave that off unless you trust
  every tool on the hostname.
- The pairing link carries the token in its query, so the proxy's and Cloudflare's request logs may record it. Rotate
  it (`m17bench token --rotate`) if those logs are not yours alone.

## The web view (not built yet)

It must work under any base path: relative URLs only (`api/status`, `assets/app.js`, never `/api/status`) for pages,
assets, `fetch`, `EventSource` and websockets, with the websocket address derived from the page's own. A websocket that
takes commands must apply the same restriction: today's check covers HTTP writes only.
