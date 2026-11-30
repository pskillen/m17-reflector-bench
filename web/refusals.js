// Every refusal the bench can answer with, one sentence each, for the Send screen (and later Echo). The codes are the
// guard's (m17bench.tx.REFUSAL_CODES and bad_packet) and the public URL's; tests/web/test_refusal_words.py checks
// that every guard code is here. `ctx` carries what a sentence needs: module, limits ({spacing_s, busy_wait_s, …}),
// host.

const secs = (value, fallback) => (typeof value === "number" ? `${Math.round(value * 10) / 10}` : fallback);

export const REFUSAL_WORDS = {
  no_callsign: () => "No operator callsign is set: set a callsign in Settings first.",
  bad_callsign: () => "The callsign is not one a reflector accepts: fix it in Settings.",
  disarmed: () => "Arm sending first.",
  public_unacknowledged: (ctx) =>
    `${ctx.host ?? "This reflector"} is not on your LAN: tick the box to confirm you mean to send there.`,
  module_busy: (ctx) =>
    `Someone is talking on ${ctx.module ?? "the module"}. Waited ${secs(ctx.limits?.busy_wait_s, "10")} s, then gave up.`,
  too_long: (ctx) => `The clip is longer than the longest stream allowed (${secs(ctx.limits?.max_stream_s, "?")} s).`,
  too_soon: (ctx) => `Wait ${secs(ctx.limits?.spacing_s, "a few")} s between sends.`,
  duty_limit: () => "The bench has sent its share of air time for now: wait a minute and try again.",
  busy_sending: () => "Another send is running: wait for it to finish, or stop it.",
  link_not_ready: () => "The link is not linked for sending yet: wait a moment and try again.",
  bad_packet: () => "The guard stopped a packet that did not fit the send: this is a bench bug, please report it.",
  public_transmit: () => "Sending from the public URL is off (http.public_allow_transmit).",
  public_route: () => "That is not available through the public URL.",
  public_bearer: () => "The agent token works on loopback and the LAN only, not through the public URL.",
};

// The sentence for `code`, or `fallback` (the server's own words) for a code this page does not know.
export function refusalWords(code, ctx = {}, fallback = "") {
  const words = REFUSAL_WORDS[code];
  return words ? words(ctx) : fallback || code;
}
