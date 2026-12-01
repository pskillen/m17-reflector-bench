// Echo: turn the delayed echo on or off, change its settings, and watch what it does. Every change is one
// `PUT api/echo`; a 400 is shown by the field it names. The replay itself is an ordinary guarded send, so echo only
// answers while sending is armed: the arm block (ArmControl, from Send) is here too. Through the public URL without
// transmit, the switch only turns echo off.
import htm from "htm";
import { h } from "preact";
import { useState } from "preact/hooks";
import { api } from "../api.js";
import { clockTime, useNow } from "../format.js";
import { refusalWords } from "../refusals.js";
import { access, echo, links, setEcho, tx } from "../state.js";
import { ArmControl, armSending } from "./send.js";

const html = htm.bind(h);

const FIELDS = ["delay_s", "sources", "max_s", "target", "meta"];

// Why an echo was skipped, dropped or not sent, in words. `refused` carries the guard's code.
const REASONS = {
  not_allowed: "not on the list",
  ours: "our own stream",
  empty: "no voice in it",
  too_long: "longer than the longest to echo",
  new_stream: "the same call keyed up again",
  off: "echo was turned off",
};

const PHASES = {
  skipped: "skipped",
  replaced: "replaced by a newer stream",
  dropped: "dropped",
  sent: "echoed",
  refused: "not sent",
  stopped: "stopped",
  failed: "failed",
};

export function echoReason(row, ctx = {}) {
  if (!row.reason) return "";
  if (row.phase === "refused") return refusalWords(row.reason, ctx, row.reason);
  return REASONS[row.reason] ?? row.reason;
}

// The settings field a 400's words name, or null.
export function fieldOf(words = "") {
  const found = FIELDS.find((field) => words.includes(field));
  if (found) return found;
  return /\bno link\b/.test(words) ? "target" : null;
}

function Toggle({ state, change, busy }) {
  const canSend = access.value.transmit;
  return html`<label class="toggle">
    <input
      type="checkbox"
      checked=${Boolean(state.enabled)}
      disabled=${busy || (!canSend && !state.enabled)}
      onChange=${(event) => change({ enabled: event.currentTarget.checked })}
      data-test="echo-toggle"
    />
    Echo ${state.enabled ? "on" : "off"}
  </label>`;
}

function Sources({ sources, change, disabled, operator }) {
  const [entry, setEntry] = useState("");
  function add(event) {
    event.preventDefault();
    const call = entry.trim().toUpperCase();
    if (!call) return;
    if (!sources.includes(call)) change({ sources: [...sources, call] });
    setEntry("");
  }
  return html`<div class="echo-sources" data-test="echo-sources">
    <span class="muted small">Answer</span>
    <div class="chips">
      ${sources.length
        ? sources.map(
            (call) => html`<span key=${call} class="chip mono" data-call=${call}>
              ${call}
              <button
                type="button"
                class="chip-x"
                aria-label=${"Remove " + call}
                disabled=${disabled}
                onClick=${() => change({ sources: sources.filter((s) => s !== call) })}
              >
                ×
              </button>
            </span>`,
          )
        : html`<span class="muted">you (${operator || "the operator callsign"})</span>`}
    </div>
    <form class="row" onSubmit=${add}>
      <input
        value=${entry}
        onInput=${(event) => setEntry(event.currentTarget.value)}
        placeholder="callsign"
        aria-label="Add a callsign"
        disabled=${disabled}
      />
      <button type="submit" disabled=${disabled || !entry.trim()}>Add</button>
    </form>
    <p class="muted small">A call without a suffix also answers its suffixed forms.</p>
  </div>`;
}

function Settings({ state, change, errors, disabled }) {
  const limits = tx.value?.limits ?? {};
  const maxStream = limits.max_stream_s ?? 30;
  const linkList = links.value;
  const error = (field) => errors[field] && html`<span class="error small" data-field=${field}>${errors[field]}</span>`;
  const number = (field) => (event) => {
    const value = Number(event.currentTarget.value);
    if (event.currentTarget.value !== "" && !Number.isNaN(value)) change({ [field]: value });
  };
  return html`<section class="panel" aria-label="Echo settings">
    <h2>Settings</h2>
    <div class="filters">
      <label
        >Delay (s)
        <input type="number" min="0.5" max="60" step="0.5" value=${state.delay_s} onChange=${number("delay_s")} disabled=${disabled} data-test="echo-delay" />
        ${error("delay_s")}
      </label>
      <label
        >Longest to echo (s)
        <input type="number" min="0.5" max=${maxStream} step="0.5" value=${state.max_s} onChange=${number("max_s")} disabled=${disabled} data-test="echo-max" />
        <span class="muted small">at most ${maxStream} s</span>
        ${error("max_s")}
      </label>
      <label
        >Replay on
        <select value=${state.target ?? ""} onChange=${(event) => change({ target: event.currentTarget.value || null })} disabled=${disabled} data-test="echo-target">
          <option value="">the link it came from</option>
          ${linkList.map((l) => html`<option key=${l.id} value=${l.id}>${l.id}</option>`)}
          ${state.target && !linkList.some((l) => l.id === state.target) && html`<option value=${state.target}>${state.target}</option>`}
        </select>
        ${error("target")}
      </label>
      <label
        >META
        <select value=${state.meta} onChange=${(event) => change({ meta: event.currentTarget.value })} disabled=${disabled} data-test="echo-meta">
          <option value="text">${"text: mark replays ECHO <call>"}</option>
          <option value="keep">${"keep: the original META, byte for byte"}</option>
        </select>
        ${error("meta")}
      </label>
    </div>
    <${Sources} sources=${state.sources ?? []} change=${change} disabled=${disabled} operator=${tx.value?.callsign} />
    ${error("sources")}
  </section>`;
}

function Now({ state }) {
  const now = useNow(250);
  const pending = state.pending;
  let words = "Idle: waiting for a stream to close.";
  if (state.state === "waiting" && pending) {
    const left = Math.max(0, ((pending.dueAt ?? now) - now) / 1000);
    words = `Waiting: replaying ${pending.src} on ${pending.link} in ${left.toFixed(1)} s`;
  } else if (state.state === "replaying") {
    words = "Replaying now.";
  }
  return html`<p data-test="echo-state" data-state=${state.state}><strong>${words}</strong></p>`;
}

function Recent({ rows }) {
  const limits = tx.value?.limits ?? {};
  if (!rows.length) return html`<p class="muted" data-test="echo-recent">Nothing echoed or skipped yet.</p>`;
  return html`<ul class="rows echo-recent" data-test="echo-recent">
    ${rows.map((row, i) => {
      const link = links.value.find((l) => l.id === row.link);
      const why = echoReason(row, { module: link?.module, limits, host: link?.host });
      return html`<li key=${`${row.utc}-${row.sid}-${i}`} class="row" data-phase=${row.phase} data-reason=${row.reason ?? ""}>
        <span class="mono">${clockTime(row.utc)}</span>
        <span class="mono">${row.src}</span>
        <span class=${"badge " + (row.phase === "sent" ? "sent" : "plain")}>${PHASES[row.phase] ?? row.phase}</span>
        ${why && html`<span>${why}</span>`}
        ${row.send && html`<span class="muted small mono">${row.send}</span>`}
      </li>`;
    })}
  </ul>`;
}

// The reflectors echo may send to that are off the LAN and not yet in tx.public_ok: the links it targets (its
// `target`, else every running link) whose resolved address is outside the LAN.
function unconfirmedHosts(target) {
  const confirmed = new Set((tx.value?.public_ok ?? []).map((host) => String(host).trim().toLowerCase()));
  const hosts = links.value
    .filter((link) => link.running && (!target || link.id === target) && link.status?.off_lan)
    .map((link) => link.host)
    .filter((host) => !confirmed.has(String(host).trim().toLowerCase()));
  return [...new Set(hosts)];
}

// The acknowledgement for those reflectors: ticked, it goes with the next arm (or, already armed, with a re-arm for
// the time left), which saves the hosts to tx.public_ok. Without it every echo is refused public_unacknowledged.
function PublicOk({ hosts, acked, setAcked, armed, onRefuse }) {
  const [busy, setBusy] = useState(false);
  async function confirm() {
    setBusy(true);
    try {
      const minutes = Math.max(1, Math.ceil((tx.value?.remaining_s ?? 60) / 60));
      await armSending({ minutes: String(minutes), publicOk: hosts });
    } catch (failure) {
      onRefuse(failure);
    } finally {
      setBusy(false);
    }
  }
  return html`<div class="row" data-test="echo-public-ok-row">
    <label class="toggle">
      <input type="checkbox" checked=${acked} onChange=${(event) => setAcked(event.currentTarget.checked)} data-test="echo-public-ok" />
      I mean to send to ${hosts.join(", ")}, ${hosts.length === 1 ? "a reflector" : "reflectors"} outside this LAN (saved to tx.public_ok)
    </label>
    ${armed &&
    html`<button type="button" onClick=${confirm} disabled=${busy || !acked} data-test="echo-public-ok-confirm">Confirm</button>`}
  </div>`;
}

export function Echo() {
  const state = echo.value;
  const [busy, setBusy] = useState(false);
  const [acked, setAcked] = useState(false);
  const [errors, setErrors] = useState({});
  const [refusal, setRefusal] = useState(null);
  const canSend = access.value.transmit;
  const armed = Boolean(tx.value?.armed);

  async function change(body) {
    setBusy(true);
    setRefusal(null);
    try {
      setEcho(await api("api/echo", { method: "PUT", body }));
      setErrors({});
    } catch (failure) {
      const words = failure.refusal ? refusalWords(failure.refusal, {}, failure.error) : failure.error ?? failure.message;
      const field = failure.status === 400 ? fieldOf(failure.error) : null;
      if (field) setErrors({ [field]: words });
      else setRefusal(words);
    } finally {
      setBusy(false);
    }
  }

  if (!state) return html`<p class="muted">Reading the echo settings…</p>`;
  const hosts = canSend ? unconfirmedHosts(state.target) : [];
  const onRefuse = (f) => setRefusal(f.refusal ? refusalWords(f.refusal, {}, f.error) : f.error ?? f.message);
  return html`<div class="echo">
    <section class="panel" aria-label="Echo">
      <h2>Echo</h2>
      <p class="muted small">Plays back what it hears a moment after the stream ends, as an ordinary guarded send.</p>
      <div class="row">
        <${Toggle} state=${state} change=${change} busy=${busy} />
      </div>
      ${!canSend && html`<p class="muted small" data-test="echo-public">${refusalWords("public_transmit")} Echo can only be turned off here.</p>`}
      ${canSend &&
      !armed &&
      html`<div class="echo-disarmed" data-test="echo-disarmed">
        <p>Echo replies only while sending is armed.</p>
        <div class="row"><${ArmControl} prefix="echo" publicOk=${acked && hosts.length ? hosts : null} onRefuse=${onRefuse} /></div>
      </div>`}
      ${canSend && armed && html`<div class="row"><${ArmControl} prefix="echo" /></div>`}
      ${hosts.length > 0 && html`<${PublicOk} hosts=${hosts} acked=${acked} setAcked=${setAcked} armed=${armed} onRefuse=${onRefuse} />`}
      ${refusal && html`<p class="error" role="alert" data-test="echo-refusal">${refusal}</p>`}
      <${Now} state=${state} />
    </section>
    <${Settings} state=${state} change=${change} errors=${errors} disabled=${busy || !canSend} />
    <section class="panel" aria-label="Recent echoes">
      <h2>Recent</h2>
      <${Recent} rows=${state.recent ?? []} />
    </section>
  </div>`;
}
