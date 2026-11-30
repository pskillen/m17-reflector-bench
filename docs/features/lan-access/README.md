# LAN access

**Status:** shipped: `m17bench serve --lan <address>` listens on one private LAN address, over HTTPS with the bench's
own CA by default; `m17bench token`, `pair` and `tls` manage the token, the pairing link and the CA. The web page that
uses pairing comes with the web view.

The daemon listens on `127.0.0.1` unless told otherwise. To use it from a phone or another computer on the same
network, give it one address of this computer on that network. Keep it off the internet: the bench refuses public
addresses, and nothing here is meant to face one. The one exception is opt-in: a published URL behind Cloudflare Access
and a reverse proxy, from which the bench will not transmit ([public URL](../public-access/README.md)).

## Choosing the listen address

`serve --lan ADDRESS` (or `http.bind` in the config) takes one numeric address:

- **Accepted:** exactly the ranges the bench CA can vouch for: loopback (`127.0.0.0/8`, `::1`) and the private LAN
  ranges `10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16` and `fd00::/8`. The one list lives in `m17bench.netaddr`
  (`LAN_NETWORKS`); the CA's name constraints use it too.
- **Refused:** every interface (`0.0.0.0`, `::`, `*`, empty), names (`localhost`, a host name), scoped IPv6
  (`fe80::1%eth0`), IPv4-mapped IPv6, multicast, any public address, and the special ranges outside that list, such
  as link-local (`169.254.x`, `fe80::1`), benchmarking (`198.18.x`), documentation (`192.0.2.x`) and `fc00::/8`.
  The refusal says "use a private LAN or loopback address" and exits 2.

The operating system must also let the bench bind it, so it has to be an address this computer holds.

## The token and pairing

Every request needs the token in `<data>/secret` (32 hex characters, mode 0600, made on first use), from any address,
loopback included:

- **Scripts and the CLI** send `Authorization: Bearer <token>`. `m17bench token` prints it, which also works over SSH.
- **Browsers** pair once: the pairing link carries the token as `?t=`; opening it sets the `m17bench` cookie (an HMAC of the
  token, `HttpOnly`, `SameSite=Strict`, and `Secure` over HTTPS) and redirects to the same page without `t`.
  `m17bench pair` prints the link and a QR code to scan with a phone; `--json` gives `url`, `host`, `port`, `tls` and
  `token`. It uses the running daemon's address, else the one the config would give.
- **Rotation** (`m17bench token --rotate`, which asks first unless `--yes`, or `POST /api/token/rotate`) writes a new
  token. Every cookie and Bearer token made from the old one fails on its next request; pair again.

`serve` prints `pair a browser:` with the link only when its output is a terminal; to a log or a pipe it prints
`pair a browser: run m17bench pair` instead, so the token is not written down by accident.

The `Host` header must be the listen address, `localhost` or `127.0.0.1` (with the listening port or none), and a cookie-paired
write must carry an `Origin` matching it; see [API auth](../../reference/api.md#auth). `http.public_url` adds one
more accepted name, with its own cookie and Origin rules ([public URL](../public-access/README.md)).

## HTTPS

Phone browsers keep some features (the camera, the microphone) for secure pages, and a LAN is not a private wire, so
a LAN listener serves **HTTPS by default**. `http.tls` is `auto` (the default: on for a LAN address, off for
loopback), `on` or `off`; `serve --tls` / `--no-tls` overrides it for one run. There is one listener: plain HTTP to an
HTTPS port fails, and nothing redirects it.

Plain HTTP on a LAN address needs a named flag, because the token (which can arm the transmitter) would cross the
network in the clear. With TLS off on a non-loopback address, `serve` exits 2 with "plain HTTP on a LAN address sends
the token unencrypted; add --allow-plain-http to do it anyway", unless `--allow-plain-http` is given or the config has
`http.allow_plain_http: true`. When allowed it prints one warning line to stderr, and `m17bench pair` prints the same
warning for such an address.

The bench makes its own certificates, in-process, under `<data>/tls/` (mode 0700):

- **A private CA** (`ca.pem`, key `ca-key.pem` mode 0600), made on first use: EC P-256, ten years, a CA with path
  length 0, allowed only to sign certificates, with **critical name constraints** that permit only `10.0.0.0/8`,
  `172.16.0.0/12`, `192.168.0.0/16`, `127.0.0.0/8`, `::1`, `fd00::/8` and the name `localhost`. Even a stolen CA key
  cannot vouch for a public site. Install `ca.pem` (or the DER `.crt`) once on each phone or browser that pairs.
- **A server certificate** (`server.pem`, key `server-key.pem`): EC P-256, 397 days, naming the listen address,
  `127.0.0.1` and `localhost`, for server authentication only. It is **reissued at start** when the listen address is
  not among its names (say, a new DHCP lease) or it expires within 30 days. That never changes the CA, so phones need
  nothing new.

`daemon.json` records `tls` and `ca` (the CA path), and the CLI's client then talks HTTPS and trusts that CA alone.

| Command | Does |
| ------- | ---- |
| `m17bench tls show [--json]` | The CA path, SHA-256 fingerprint and expiry, and the server certificate's names; changes nothing |
| `m17bench tls setup [--json]` | Makes the CA and server certificate for the listen address if needed, then shows them |
| `m17bench tls ca [-o FILE [--der]] [--json]` | The CA certificate's details; `-o` saves a copy, PEM or DER (`.crt`, which Android's picker takes) |
| `m17bench tls rotate-ca --yes` | A new CA and server certificate. Every phone must install the new CA; restart a running daemon |

The fingerprint is colon-separated upper-case hex, the form Android and Chrome show, so it can be compared by eye.

Over the API, behind the same token: `GET /api/tls` (`on`, `fingerprint`, `not_after`), `GET /api/tls/ca.pem` and
`GET /api/tls/ca.crt` (the CA certificate only, never a key; 404 when the daemon is not serving HTTPS),
`GET /api/pair` and `GET /api/pair.svg` (the pairing link and its QR code).

## Check it by hand

```bash
D=$(mktemp -d)
m17bench serve --data "$D" --lan 127.0.0.1 --tls --port 0 &     # loopback is inside the CA's ranges
m17bench pair --data "$D" --no-qr                                # https://127.0.0.1:<port>/?t=...
PORT=$(jq .port "$D/daemon.json")
curl --cacert "$D/tls/ca.pem" -H "Authorization: Bearer $(m17bench token --data "$D")" "https://127.0.0.1:$PORT/api/status"
curl -s "http://127.0.0.1:$PORT/api/status" || echo "no plain HTTP"
kill %1
m17bench serve --data "$D" --lan 0.0.0.0                         # refused: every interface, exit 2
```

## Known gaps

- Until a phone trusts the CA, someone on the same Wi-Fi who can intercept the first visit could read the pairing
  link. Install the CA before pairing on a shared network.
- Browsers send the `m17bench` cookie to every port on the same host, so another web service on this computer could read it.
