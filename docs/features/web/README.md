# Web view

**Status:** shipped in part: the shell, Live, Library and Recording screens; more screens follow. The page is `web/` (served by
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

Screens are chosen by the address's hash: `#/live` (the default; an unknown hash shows Live too), `#/library` and
`#/recording/<id>` (reached from Library or Live, not listed itself). On a wide screen they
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
  and badges for missing, repeated, CRC-failed and late frames, or "not recorded". A recorded stream's SRC → DST
  opens its Recording.

**Library** lists the recordings on disk (`GET api/recordings`), newest first, 100 a page (Newer / Older). Filters:
source callsign, link, since a date (UTC), "has issues" (not whole), "sent by us", and label (matches a label or tag,
ignoring case). Each row shows the time, SRC → DST, length, frames, the same badges as Live, "sent" for what the bench
sent, and its label and tags; tapping it opens the Recording. The list re-reads itself on `recording_changed` and
`recording_deleted`, so new recordings, label changes and deletions (here, elsewhere or by retention) show at once.
The filters last while the page is open; nothing is kept in browser storage.

**Recording** (`#/recording/<id>`) shows one recording:

- **Audio**: a player for the WAV of each decoder that decoded it, with a switch between them (c2fx, libcodec2), or
  why there is none.
- **Report**: "Whole", or the report's reasons (such as "1 frame missing: 10"), and the counts.
- **Frames** (`GET api/recordings/<id>/frames`): one cell per frame slot from the first to the last, then one per
  trailer, auth or sig packet. Colour and shape give the class: green in order (a grey edge after a gap), a dashed
  grey outline for missing, amber for repeats (rounded top) and out-of-order frames (short), red for conflicting
  repeats (outlined) and CRC failures (hollow), a grey dot for trailers added by the path, a blue dot for auth and
  sig. Tapping a cell shows its frame number, class, and each packet in it with its arrival time and payload in hex.
- **Timing**: the time between packets in arrival order as a small line chart, with the 40 ms frame line and the
  report's p50, p95 and max.
- **LSD**: the TYPE field decoded (mode, data, encryption, CAN, signed), the META text, and each LSD change, marked
  when not allowed there.
- **Files**: download links for the packets, the codec payload, the WAVs, the report and the card.
- **Label**: label, tags and notes (`PATCH`), and **Delete…**, which asks once more, deletes (`DELETE`) and goes back
  to Library.

Recordings can hold other people's callsigns and voices: the page offers no sharing link and keeps nothing about a
recording in browser storage; its files are served `Cache-Control: no-store`.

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
of `{id, label, view, hidden?, parent?}` each new screen joins (a view gets the hash's further parts as `args`; a
`hidden` screen is not in the list and marks its `parent` current). `state.js`'s `recordingEvent` holds the last
recording event; `format.js` has the shared `badges(counts)`, `dateTime(utc)` and `recordingFile(id, name)`.
Elements tests rely on carry `data-test` attributes (`tx-band`, `tx-stop`, `link-card`, `activity-row`,
`not-paired`, `library-row`, `rec-player`, `frame-cell` (with `data-fn`, `data-cls`), `frame-detail`, `rec-label`,
`rec-save`, `rec-delete`, `rec-delete-confirm`, `filter-*`).

`M17BENCH_WEB_DIR` serves another copy of `web/` (for working on the page without reinstalling); a wheel carries the
page as `m17bench/web`.

## Testing

Browser tests in `tests/e2e/` (marker `e2e`, left out of `scripts/check.sh`; run them with `scripts/e2e.sh`, and in
CI's `e2e` job) drive Chromium through Playwright against a real bench linked to the loopback fake reflector. They
cover pairing, the Live screen hearing a stream, the TX band and its Stop, a stream with a dropped frame through
Library and Recording (badge, frame strip, label and the label filter, delete), and no sideways scrolling at phone and
desktop widths. The same page is also tested as the owner publishes it: `tests/e2e/_proxy.py`'s prefix shim stands
in for the reverse proxy (it serves the bench's app at `https://m17.example.test:<port>/m17/` over HTTPS, strips
`/m17` and adds the proxy headers; Chromium maps the made-up name to 127.0.0.1), and the test checks that every
request stays under `/m17/`, the cookie is `Secure` on that path, sending is off, Stop still works, and a recording's
audio loads from under `/m17/`. Failures
leave a screenshot and a Playwright trace in `test-results/`.

See also: [HTTP API](../../reference/api.md#the-web-view-and-the-live-socket), [daemon](../daemon/README.md).
