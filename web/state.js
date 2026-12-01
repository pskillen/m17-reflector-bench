// What the page knows, as signals. `applyStatus` takes a whole status (the socket's `hello`, or `GET api/status`);
// `applyEvent` takes one daemon event from the socket. Views only read these.
import { batch, signal } from "@preact/signals";

export const RECENT = 50; // closed streams kept in the activity list
const STRIP = 600; // frame cells kept per open stream

export const status = signal(null); // the last whole status
export const links = signal([]); // status.links, kept current by link_status and stream events
export const tx = signal(null); // status.tx, kept current by tx_state
export const access = signal({ public: false, transmit: true, auth: "token" });
// Open streams by key: {link, stream, sid, src, dst, frames, missing, cells: [[fn, class]], seen}
export const active = signal({});
export const recent = signal([]); // the last RECENT stream_close events, newest first
export const paired = signal(true); // false after any 401
// Signed in by the gateway, not paired: an `access` on the public URL with http.auth cloudflare or off.
export function gatewaySignIn(value) {
  return Boolean(value.public) && (value.auth ?? "token") !== "token";
}
export const connected = signal("connecting"); // connecting | open | closed
export const notice = signal(null); // {words, at}: the last failed action, shown until dismissed
// The last recording_changed or recording_deleted event: Library and Recording re-read when it changes.
export const recordingEvent = signal(null);
// Browser-clock milliseconds at which each link last heard its reflector (from last_packet_age_s and stream events).
export const heard = signal({});
// When this page first saw the current send (tx.current.id), for the TX band's elapsed seconds.
export const txSeen = signal(null);
// The last send this page saw start: the send_started body plus `at` (browser ms) and `finished` (the send_finished
// body, or null while it runs).
export const lastSend = signal(null);
// Browser-clock milliseconds when arming ends (from remaining_s, so a skewed phone clock still agrees).
export const armedUntil = signal(null);
// status.echo, kept current by echo events; a pending echo also carries `dueAt` (browser ms, from due_in_s).
export const echo = signal(null);

const ECHO_RECENT = 10;
const ECHO_ENDS = new Set(["sent", "refused", "stopped", "failed"]);

export function setEcho(next) {
  if (!next) {
    echo.value = null;
    return;
  }
  const pending = next.pending ? { ...next.pending, dueAt: Date.now() + (next.pending.due_in_s ?? 0) * 1000 } : null;
  echo.value = { ...next, pending };
}

// One `echo` event: `waiting` and `replaying` move the state, the other phases are outcomes for the recent list.
function echoEvent(event) {
  const now = echo.peek();
  if (!now) return;
  const { type, ...row } = event;
  const where = (p) => p && p.sid === row.sid && p.link === row.link;
  let { state, pending, recent } = now;
  if (row.phase === "waiting") {
    state = "waiting";
    const due = row.delay_s ?? 0;
    pending = { link: row.link, src: row.src, sid: row.sid, due_in_s: due, dueAt: Date.now() + due * 1000 };
  } else if (row.phase === "replaying") {
    state = "replaying";
    pending = null;
  } else {
    if (ECHO_ENDS.has(row.phase) && state === "replaying") state = "idle";
    if (where(pending) && row.phase !== "replaced") {
      pending = null;
      if (state === "waiting") state = "idle";
    }
    recent = [row, ...(recent ?? [])].slice(0, ECHO_RECENT);
  }
  echo.value = { ...now, state, pending, recent };
}

function setTx(next) {
  const now = Date.now();
  tx.value = next;
  armedUntil.value = next?.armed ? now + (next.remaining_s ?? 0) * 1000 : null;
  const id = next?.current?.id ?? null;
  if (id === null) txSeen.value = null;
  else if (txSeen.peek()?.id !== id) txSeen.value = { id, at: now };
}

function hear(linkId, at = Date.now()) {
  heard.value = { ...heard.peek(), [linkId]: at };
}

export function applyStatus(next) {
  const now = Date.now();
  batch(() => {
    status.value = next;
    links.value = next.links ?? [];
    if (next.access) access.value = next.access;
    setTx(next.tx ?? null);
    if (next.echo) setEcho(next.echo);
    const before = active.peek();
    const open = {};
    for (const link of next.links ?? []) {
      for (const s of link.active_streams ?? []) {
        const kept = before[s.stream];
        open[s.stream] = { link: link.id, cells: [], seen: now, ...kept, ...s };
      }
    }
    active.value = open;
    const ages = {};
    for (const link of next.links ?? []) {
      if (typeof link.last_packet_age_s === "number") ages[link.id] = now - link.last_packet_age_s * 1000;
    }
    heard.value = ages;
    paired.value = true;
  });
}

function updateLink(id, change) {
  const list = links.peek();
  if (!list.some((link) => link.id === id)) return false;
  links.value = list.map((link) => (link.id === id ? change(link) : link));
  return true;
}

// Returns false when the event names something this page has not seen (a new link): the caller re-reads the status.
export function applyEvent(event) {
  let known = true;
  batch(() => {
    switch (event.type) {
      case "link_status": {
        const { type, utc, link: id, ...fields } = event;
        known = updateLink(id, (link) => ({ ...link, state: fields.state, status: { ...link.status, ...fields } }));
        break;
      }
      case "stream_open":
        active.value = {
          ...active.peek(),
          [event.stream]: { ...event, frames: 0, missing: 0, cells: [], seen: Date.now() },
        };
        hear(event.link);
        break;
      case "stream_progress": {
        const open = active.peek()[event.stream];
        if (open) {
          const cells = open.cells.concat(event.classes ?? []).slice(-STRIP);
          active.value = { ...active.peek(), [event.stream]: { ...open, ...event, type: open.type, cells } };
        }
        hear(event.link);
        break;
      }
      case "stream_close": {
        const { [event.stream]: closed, ...rest } = active.peek();
        active.value = rest;
        recent.value = [{ ...event, opened: closed?.seen ?? null }, ...recent.peek()].slice(0, RECENT);
        hear(event.link);
        break;
      }
      case "recording_changed":
      case "recording_deleted":
        recordingEvent.value = event;
        break;
      case "send_started":
        lastSend.value = { ...event, at: Date.now(), finished: null };
        break;
      case "send_finished": {
        const last = lastSend.peek();
        if (last?.send === event.send) lastSend.value = { ...last, finished: event };
        break;
      }
      case "echo":
        echoEvent(event);
        break;
      case "tx_state": {
        const { type, utc, ...state } = event;
        setTx(state);
        break;
      }
    }
  });
  return known;
}
