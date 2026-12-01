# Changelog

Versions are bare SemVer (`0.1.0`, `0.1.0-rc.1`). Each release on GitHub takes its notes from its section here.

## Unreleased

### Added

- **Sign-in mode for the public URL** (`http.auth`). `token` (the default) is the pairing cookie as before;
  `cloudflare` admits a public request on Cloudflare Access's own signed token (`Cf-Access-Jwt-Assertion`, checked
  against the team's keys and the application's AUD tag, `http.cloudflare`), with no pairing; `off` asks for nothing
  and warns at start. Loopback and LAN access is unchanged in every mode. `GET /api/status` `access` gains `auth`.

### Fixed

- **Phones losing their pairing.** The pairing cookie was a session cookie, which phone browsers drop. It now lasts
  `http.cookie_days` (default 365 days), on the public URL and locally.
- **Reflectors that ignore listen-only requests.** A reflector that never answers `LSTN` (neither accepting nor
  refusing it) left the link stuck in `linking`, asking every 5 s for ever. The link now falls back to `CONN` after
  three unanswered `LSTN`s, as it already did after a refusal, and says why on the link card (`fallback_reason`).
- **Echo to a reflector off the LAN.** The Echo screen said "tick the box" when an echo to a public reflector was
  refused, but had no box. It now shows the confirmation tickbox for each off-LAN reflector echo may send to, sent
  with Arm (or Confirm while armed) and saved to `tx.public_ok`. Link status gains `off_lan`.
- **Backing off.** Unanswered link requests are now resent with a doubling wait (5 s up to 5 minutes) instead of
  every 5 s, so a reflector that is down or ignoring us is not hammered.

## 0.1.0

The first release: a bench for watching, recording and testing an M17 reflector module, as an ordinary client.

### What it does

- **Capture.** Link to a reflector module listen-only (falling back to talk mode when the reflector refuses
  listening) and record every stream that passes: the raw packets, the Codec 2 payload, a report and a WAV per
  decoder. Import `.m17s` files the same way.
- **Reports.** Each stream gets a report saying whether it arrived whole and, if not, why: missing, damaged,
  conflicting, out-of-order and late frames, timing, META text. `m17bench report`, `recordings ls`, and the WAVs to
  listen to.
- **The daemon.** `m17bench serve` holds every configured link, records them, prunes old recordings by age or size,
  and answers an HTTP API and an event stream. `m17bench wait` and `m17bench watch` follow it from scripts.
- **Sending, through the guard.** `m17bench arm` and `m17bench send` put a short test clip (a built-in, a WAV, a
  recording) on a module. Every transmission goes through one guard with fixed limits: an arming window, a quiet
  module, spacing between streams, a duty limit, a maximum length, and an explicit list of public reflectors you may
  test on. Each send is kept as a recording of its own.
- **Delayed echo.** Replays your own streams back onto the module after a short delay, through the same guard. It is
  off by default and every time the daemon starts.
- **A web view for phone and desktop.** Live, Library, Recording, Send, Echo, Settings and Compare screens, over HTTPS
  on your LAN with the bench's own CA and a pairing QR code.
- **A public URL, if you opt in.** Behind a reverse proxy such as Cloudflare Access, the web view (and only the web
  view) can be reached from outside; arming and sending from there stay off unless you turn them on.
- **Compare.** Two streams frame by frame (what was sent against what arrived), with automatic alignment, and a
  check of how far two Codec 2 decoders differ on the same bits. On the command line, over HTTP and on the Compare
  screen.
- **A guide for agents.** `docs/guide/agents.md`: which interface to use, the fields to test, a worked send, receive
  and compare loop, and what each refusal means.

### Limits

- Audio needs a decoder the bench does not ship: c2fx's command-line tools (built from a c2fx checkout) or a system
  libcodec2. Without one, everything but the WAVs and the decoder check works.
- The browser tests run in Chromium only.
- Not on PyPI: install the wheel from this GitHub release (see `docs/guide/install.md`).
- No packet mode, no reflector mode, no MCP server in this version.

### Licences

m17bench is MIT. c2fx is MIT too, but its NOTICE records that its quantiser table values come from Codec 2 (LGPL-2.1)
and that an MIT grant for them from the Codec 2 authors has not yet been requested. The bench holds no codec code or
tables; the built-in clips are bitstreams made with c2fx, so read c2fx's NOTICE before redistributing them.
libcodec2 is never bundled: the bench uses it only if it is already installed.
