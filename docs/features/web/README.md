# Web view

**Status:** shipped in part: the shell and the Live screen; more screens follow. The page is `web/` (served by
`src/m17bench/server/static.py`), live through the read-only websocket `GET /api/ws`.

The web view is the bench in a browser: which links are up, what is being received right now, and what has just been
heard, on a desktop or a phone. It reads the same daemon as the CLI and changes nothing the API does not allow.

## Opening it

1. Run the daemon: `uv run m17bench serve` (add `--lan <address>` to reach it from a phone on the LAN, see
   [LAN access](../lan-access/README.md)).
2. Run `uv run m17bench pair` and open the link it prints (or scan its QR code). The link sets the `m17bench` cookie
   in that browser and lands on the page; from then on `http://127.0.0.1:8770/` opens it directly.

A browser that is not paired (or whose cookie a token rotation made stale) shows "Not paired: open the pairing link
from `m17bench pair`" in place of the screen. The page itself and its files need no cookie; everything it reads does.

## Screens

Screens are chosen by the address's hash: `#/live` (the default; an unknown hash shows Live too). On a wide screen they
are a rail on the left; at 700 px wide or less, a bar along the bottom.

**Live** shows:

- **A card per link**: its id, `host:port` and module, its state (`idle`, `linking`, `linked`, `relinking`, `refused`,
  `stopped`) and a colour for it (grey idle, green linked, blue receiving, red transmitting or refused), the
  reflector's designation, the mode (`listen`, `talk`, `conn-fallback`), when the reflector was last heard, the
  relink count, and a **Capture** switch (`PUT api/links/{id}/capture`).
- **A card per stream being received**: SRC → DST, the frame count as it climbs, and a strip with one cell per frame
  as packets arrive: green in order, grey for frames a gap skipped, orange for repeats and late frames, red for CRC
  failures and conflicting repeats (the classes of the [report](../../reference/report.md)).
- **Activity**: the last 50 streams that closed since the page opened, newest first: time, SRC → DST, length, frames,
  and badges for missing, repeated, CRC-failed and late frames, or "not recorded".

## The TX band

While the bench is sending (`tx.state` `transmitting` or `waiting_for_module`), a full-width red band stays at the
top of every screen: the callsign, the link and module, the seconds since this page saw the send start, and **Stop**
(`POST api/tx/stop`). While sending is armed but idle, an amber strip shows the minutes left and **Disarm**
(`POST api/tx/disarm`). Both work from the [public URL](../public-access/README.md) too.

## Under a path, behind a proxy

The page works at any base path, so a reverse proxy can publish it as `https://tools.example.net/m17/` (see
[public URL](../public-access/README.md)). For contributors, AGENTS.md rule 6:

- Every URL the page uses is relative: `api/status`, `assets/app.js`, `new URL("api/ws", location.href)`; never one
  starting with `/`. The import map's entries are relative too (`./assets/vendor/preact.mjs`).
- The live feed is the websocket `api/ws`, not `EventSource`: browsers send no `Origin` with `EventSource`, and the
  public URL refuses `GET /api/events` without it. The websocket's address comes from the page's own, `wss:` under
  HTTPS.
- Browser storage keys and cookie names start with `m17bench`.

`tests/web/test_relative_urls.py` scans `web/` (not `web/vendor/`) and fails on a URL that starts with `/` or a
storage key that does not start with `m17bench.`.

## How it is built

No build step: Preact, htm and Preact Signals are vendored in `web/vendor/` (versions and SHA-256s in
`web/vendor/VERSIONS.md`) and loaded as ES modules through the page's inline import map, which the CSP allows by its
hash. `web/api.js` has `api(path, {method, body})` and `connectEvents()`; `web/state.js` holds the signals (`status`,
`links`, `tx`, `access`, `active`, `recent`, `paired`, `connected`); `web/views/shell.js` exports `SCREENS`, the list
of `{id, label, view}` each new screen joins. Elements tests rely on carry `data-test` attributes (`tx-band`,
`tx-stop`, `link-card`, `activity-row`, `not-paired`).

`M17BENCH_WEB_DIR` serves another copy of `web/` (for working on the page without reinstalling); a wheel carries the
page as `m17bench/web`.

## Testing

Browser tests in `tests/e2e/` (marker `e2e`, left out of `scripts/check.sh`; run them with `scripts/e2e.sh`, and in
CI's `e2e` job) drive Chromium through Playwright against a real bench linked to the loopback fake reflector. They
cover pairing, the Live screen hearing a stream, the TX band and its Stop, and no sideways scrolling at phone and
desktop widths. The same page is also tested as the owner publishes it: `tests/e2e/_proxy.py`'s prefix shim stands
in for the reverse proxy (it serves the bench's app at `https://m17.example.test:<port>/m17/` over HTTPS, strips
`/m17` and adds the proxy headers; Chromium maps the made-up name to 127.0.0.1), and the test checks that every
request stays under `/m17/`, the cookie is `Secure` on that path, sending is off, and Stop still works. Failures
leave a screenshot and a Playwright trace in `test-results/`.

See also: [HTTP API](../../reference/api.md#the-web-view-and-the-live-socket), [daemon](../daemon/README.md).
