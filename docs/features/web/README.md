# Web view

**Status:** Shipped: Live, Library, Recording, Compare, Send, Echo, Settings. The page is `web/` (served by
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
On the public URL with `http.auth` `cloudflare` or `off` there is no pairing: the page never shows Not paired there,
and a lapsed Cloudflare Access token shows "Signed out: reload the page to sign in again"
([sign-in modes](../public-access/README.md#sign-in-modes)).

## Screens

Screens are chosen by the address's hash: `#/live` (the default; an unknown hash shows Live too), `#/library`,
`#/recording/<id>` (reached from Library or Live, not listed itself), `#/compare/<a>/<b>` and `#/compare/<a>`
(reached from Library or Recording, not listed itself), `#/send` (`#/send?clip=<spec>` preselects a clip), `#/echo`
and `#/settings`. On a wide screen they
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
The filters last while the page is open; nothing is kept in browser storage. Each row has a tick box: tick two
and **Compare the two** opens Compare with the first ticked as A (a third tick drops the oldest).

**Recording** (`#/recording/<id>`) shows one recording:

- **Audio**: a player for the WAV of each decoder that decoded it, with a switch between them (c2fx, libcodec2), or
  why there is none. With two decoders on the bench it also runs the
  [decoder check](../codecs/README.md#decoder-check) on the recording: "Decoders differ by 412 at most (SNR 31.5
  dB)", or that they agree exactly, linking to `#/compare/<id>` for the detail.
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

**Compare with…** on a Recording opens Library with it ticked; tick one more and Compare.

**Compare** (`#/compare/<a>/<b>`) puts two sides side by side through `POST api/compare` (a side is a recording id,
`builtin:NAME` or a clip id; nothing is sent):

- **Summary**: "78 of 78 frames match", or "29 of 30 frames match; first mismatch at frame 5, 0 bit errors", and the
  offset when B was shifted.
- **Options**: align by frame number or find the offset (`align: auto`), and include trailers; each re-asks.
- **Frames**: two aligned strips, A above B, one column per frame: green where they are the same, red where they
  differ (with the count of differing bits under the column), grey on the side a frame is missing from (the other
  side's cell is faded). Tapping a column shows the frame's state and both payloads in hex with the differing digits
  marked.
- **Listen**: an A/B player, two `<audio>` elements on each side's audio (a recording's first WAV, a clip's decoded
  preview) with one shown at a time; **Switch to B** (or A) moves to the other at the same position, playing on if it
  was playing. With no WAV on a side the page says so.
- **Decoders**: with two decoders on the bench, the decoder check of A, one line per pair.

`#/compare/<a>` is the decoder check alone (it says when the bench has fewer than two decoders).

**Send again** on a Recording opens Send with that recording as the clip (`rec:<id>`). **Echo now** sends it back at
once (`POST api/sends` with `rec:<id>` and META text `ECHO <its source>`, on the link it came from while that link
exists), through the guard like any send; a refusal shows in the same words as on Send.

**Send** puts a clip on the air through the same [transmit guard](../transmit/README.md) as `m17bench send`; the page
only calls `POST api/tx/arm` and `POST api/sends`, and the guard decides.

- **Clip**: the built-ins and stored clips (name and length); **upload** a `.wav`, `.c2` or `.bin`
  (`POST api/clips?name=…` with the file as the body, with a progress bar; a WAV needs an encoder); or **From the
  library…**, a recording made into a clip (`POST api/clips/from-recording`, gaps skipped). **Preview** plays the
  clip decoded back from Codec 2 (`GET api/clips/<spec>/preview.wav`), what would go out on air; with no decoder the
  page says so.
- **Target**: the link (the only one by default) and its module; repeat (1-10) and the gap between passes (at least
  the guard's spacing, shown); under **Advanced**, DST (empty: the reflector module) and META text, counted against
  its 52 bytes.
- **Arm and send**: the SRC callsign the stream will carry (or "set a callsign in Settings" when there is none),
  minutes to arm for (default `tx.arm_minutes`), **Arm** / **Disarm**, and **Send**. Send is pressable while
  disarmed so the guard's own refusal is what you see. When a send is refused because the reflector is not on your
  LAN (`public_unacknowledged`), a box appears to confirm you mean to send there; ticking it and sending again arms
  with that host in `public_ok`, which saves it to `tx.public_ok`.
- **Refusals** show as one plain sentence per code (`web/refusals.js`), for example "Arm sending first." for
  `disarmed`, "Wait 5 s between sends." for `too_soon`, and "Someone is talking on T. Waited 10 s, then gave up."
  for `module_busy` (which arrives with `send_finished`, after the wait).
- **This send**: SRC → DST and link, frames sent, seconds, and the outcome (`done`, `stopped`, `refused`, `failed`)
  from `send_started` and `send_finished`, with a link to the recording of what was sent. **Recent sends** lists
  `tx.recent`.

From the [public URL](../public-access/README.md) without `http.public_allow_transmit`, Arm and Send are disabled
and the page says "Sending from the public URL is off (http.public_allow_transmit)."; choosing, uploading and
previewing clips still work, and Disarm and Stop always do.

**Echo** drives the [delayed echo](../echo/README.md); every change is one `PUT api/echo`, and a refused change
shows its words next to the field it names.

- **On / off**: the switch. Echo is off whenever the daemon starts. With sending disarmed the screen says "Echo
  replies only while sending is armed" and shows the same Arm block as Send (exported from `web/views/send.js` as
  `ArmControl`); once armed it shows the minutes left and Disarm.
- **Now**: idle; waiting, with the source, the link and a countdown to the replay (from `pending.due_in_s`, then
  the `waiting` event's `delay_s`); or replaying.
- **Settings**: delay (0.5-60 s); the longest stream to echo (at most `tx.max_stream_s`); the link to replay on, or
  "the link it came from"; META, `text` (replays marked `ECHO <call>`) or `keep` (the original META, byte for byte);
  and the callsigns to answer as chips (empty: you, the operator callsign). A call without a suffix also answers its
  suffixed forms.
- **Recent**: the last ten outcomes from `status.echo.recent` and the `echo` events: time, source, what happened, and
  why in words: "not on the list" (`not_allowed`), "our own stream" (`ours`), "no voice in it", "longer than the
  longest to echo", "the same call keyed up again", "echo was turned off", or for `refused` the guard's sentence.

From the public URL without `http.public_allow_transmit` the switch only turns echo off, and the settings are
read-only.

**Settings** is the last screen. Operator, limits and capture each save with one `PUT api/settings`, which is
refused with "disarm first" while sending is armed or a stream is going out; links use the link routes.

- **Operator**: the callsign and the link suffix, and the link callsign as the reflector sees it (`N0CALL` and `C`
  link as `N0CALL  C`). Saving a new callsign or suffix relinks every running link; Live's link cards show the link
  callsign in use.
- **Links**: each link's id, host and port, module, state, and switches for enabled, capture and the listen fallback
  (`lstn_fallback`); Edit (the module), Start or Stop, and Remove (asks first). **Add a link** takes a host, a port
  (17000 unless changed) and a module; there is no default reflector or module.
- **Limits**: how long arming lasts by default (1-240 minutes) and the longest send (1-120 s). Lowering the longest
  send below echo's longest stream lowers echo's too, and the screen says so. The fixed limits (spacing, duty cycle,
  sends an hour, the quiet and busy waits) are listed read-only, a line each.
- **Capture**: the sources to record (empty: every source), how many days to keep recordings and the most gigabytes
  to keep (empty: no limit). **Prune now** first asks the daemon which recordings the limits would delete (a dry run),
  then deletes them only when confirmed.
- **Decoders**: what `status.decoders` found, with versions and paths, and why a missing one is missing.
- **Access**: the pairing link and its QR code behind **Show** ("this link carries your token"); **Rotate the
  token**, which asks first because every paired browser and script must pair again, this one too (the page shows Not
  paired until it does); the CA certificate download when the daemon serves HTTPS; the public URL, if set, and whether
  sending from it is on, and its sign-in mode. The listener (`http`) is shown but changes only in the config file. On
  the public URL in `cloudflare` or `off` mode the pairing link is replaced by "no pairing needed", and the rotate
  confirmation says it only affects local browsers and scripts.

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
`links`, `tx`, `access`, `active`, `recent`, `paired`, `connected`, and `lastSend`: the last `send_started` with its
`send_finished`); `web/views/shell.js` exports `SCREENS`, the list
of `{id, label, view, hidden?, parent?}` each new screen joins (a view gets the hash's further parts as `args` and what follows `?` as `query`, a
`URLSearchParams`; a `hidden` screen is not in the list and marks its `parent` current). `state.js`'s `recordingEvent` holds the last
recording event; `format.js` has the shared `badges(counts)`, `dateTime(utc)` and `recordingFile(id, name)`;
`refusals.js` has `refusalWords(code, ctx, fallback)` for every refusal code (`tests/web/test_refusal_words.py`
checks it covers the guard's).
Elements tests rely on carry `data-test` attributes (`tx-band`, `tx-stop`, `link-card`, `activity-row`,
`not-paired`, `library-row`, `rec-player`, `frame-cell` (with `data-fn`, `data-cls`), `frame-detail`, `rec-label`,
`rec-save`, `rec-delete`, `rec-delete-confirm`, `rec-send-again`, `filter-*`, and on Send `send-clip`,
`send-upload`, `send-preview`, `send-link`, `send-arm`, `send-disarm`, `send-go`, `send-src`, `send-public`,
`send-public-ok`, `send-refusal` (with `data-code`), `send-progress` (with `data-outcome`)).

`M17BENCH_WEB_DIR` serves another copy of `web/` (for working on the page without reinstalling); a wheel carries the
page as `m17bench/web`.

## Testing

Browser tests in `tests/e2e/` (marker `e2e`, left out of `scripts/check.sh`; run them with `scripts/e2e.sh`, and in
CI's `e2e` job) drive Chromium through Playwright against a real bench linked to the loopback fake reflector. They
cover pairing, the Live screen hearing a stream, the TX band and its Stop, a stream with a dropped frame through
Library and Recording (badge, frame strip, label and the label filter, delete), sending from Send (refused while
disarmed with nothing on air; armed, the test clip and an uploaded `.c2` reach the fake reflector whole; off from the
public URL unless `public_allow_transmit`, and working there when it is on), and no sideways scrolling at phone and
desktop widths. The same page is also tested as the owner publishes it: `tests/e2e/_proxy.py`'s prefix shim stands
in for the reverse proxy (it serves the bench's app at `https://m17.example.test:<port>/m17/` over HTTPS, strips
`/m17` and adds the proxy headers; Chromium maps the made-up name to 127.0.0.1), and the test checks that every
request stays under `/m17/`, the cookie is `Secure` on that path, sending is off, Stop still works, and a recording's
audio loads from under `/m17/`. The Echo and Settings screens have their own tests: an armed echo of a suffixed
operator call reaching the fake marked `ECHO <call>`; a new link suffix relinking (the fake sees `LSTN` under the new
link callsign) and showing on Live's card; a link added on module R and removed; and a token rotation leaving the page
Not paired until it pairs again. Compare has its own test (two recordings ticked in Library, one missing frame 5:
"29 of 30", a grey column 5, "missing in B"; Compare with… from a Recording on a phone; and the A/B audio loading from
under `/m17/` and swapping at the same position). `tests/e2e/test_screens.py` opens every screen at phone and desktop
size with fake data, checks for sideways scrolling and console errors, and saves a screenshot of each as
`test-results/screens/<screen>-<size>.png`, which CI's `e2e` job keeps as the `screens` artifact on every run. Failures
leave a screenshot and a Playwright trace in `test-results/`.

See also: [HTTP API](../../reference/api.md#the-web-view-and-the-live-socket), [daemon](../daemon/README.md).

## Known gaps

- Some actions have no browser test: Prune now, link edit, start and stop, the Decoders and Access panels, the CA
  download, Echo now, and the views that need a decoder.
- The Compare screen marks differences per hex digit, not per bit.

Tracked in [issue 6](https://github.com/pskillen/m17-reflector-bench/issues/6).
