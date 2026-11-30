# On the air

`m17bench send` puts a real stream on a real reflector module, and through it on every radio, hotspot and linked
reflector listening there. These are the bench's rules for doing that. The guard enforces the limits; the rest is
on you.

## Our rules

- **Identify.** Every stream carries your callsign as SRC: set `operator_callsign` to your own call, and only use
  `--callsign` for another call you hold. The guard refuses to send with no callsign or one a reflector would not
  accept.
- **Listen first.** The guard waits for the module to be quiet for a second and gives up after 10 s (`module_busy`),
  but it only hears what the reflector forwards to the bench. Watch the module (`m17bench watch`) before you start a
  run of tests, and stop if someone is using it.
- **Keep tests short.** A stream is at most `tx.max_stream_s` (30 s by default). Most checks need a few seconds:
  `builtin:test_transmission` is about 2 s, `builtin:tone` 3 s.
- **Use a quiet module, or better, your own reflector.** A reflector on your LAN needs no extra step. A public one
  must be named in `tx.public_ok` (`m17bench arm --public-ok <host>`) before the bench sends to it: that is your
  statement that you may test there. Ask the reflector's operator first, and prefer a module set aside for tests.
- **Replays carry other people's audio too.** `m17bench send rec:<id>` and clips made from a recording replay what
  was captured, whoever spoke, under your `operator_callsign`, just as echo `sources` do. Only replay audio you may
  transmit.
- **The limits restart with the daemon.** Spacing, the duty limit and the hourly count are held in memory, so
  restarting the daemon starts them again. Arming is never saved either.
- **The web view is the same guard.** The [Send screen](../features/web/README.md#screens) arms and sends through
  the same API and interlocks as `m17bench arm` and `m17bench send`; nothing about these rules changes there.
- **Disarm when you are done.** Arming lasts `tx.arm_minutes` (30 by default) and is never saved, so a restart is
  always disarmed. `m17bench disarm` ends it now; `m17bench stop` ends a stream mid-way.

## Echo

[Delayed echo](../features/echo/README.md) (`m17bench echo on`) replays your streams back onto the module a couple of
seconds after you let go. By default it answers only your own callsign (`operator_callsign`); naming other calls in
`echo.sources` means the bench transmits their audio under your callsign, so only add calls whose owners have agreed.
Every echo is an ordinary send: arm first, and the limits below apply. Echo is off whenever the daemon starts, and on
a shared module it adds a stream after every one of yours, so turn it off when you are done.

## The limits and why

| Limit | Value | Why |
| ----- | ----- | --- |
| Arming window | 1-240 min, default 30 | Sending is a deliberate act with an end; a forgotten bench cannot transmit |
| Stream length | `tx.max_stream_s`, default 30 s | A test is short; a stuck sender cannot hold a module |
| Spacing | 5 s between streams | Leaves room for others to talk between tests |
| Duty | 25 % of any 10 minutes, 40 streams an hour | A bench run never takes over a shared module |
| Quiet module | 1 s of silence, wait up to 10 s | Never talk over someone |
| One at a time | One stream across all links | One person's tests, one stream on the air |
| Public reflectors | Only hosts in `tx.public_ok` | Off your LAN, you say where you may test |

These figures are constants in the code, not settings, except the arming window and the stream length. See
[transmit](../features/transmit/README.md) for how each is enforced.

## What you get

Every send is recorded as a [self recording](../features/transmit/README.md#self-recordings) (`sent_by` names the
send), so you can compare what the bench sent with what came back through the reflector or reached your radio
(`m17bench compare A B`).
