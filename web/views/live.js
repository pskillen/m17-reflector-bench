// Live: a card per link, a card per stream being received with its frames as they arrive, and the last closed streams.
import htm from "htm";
import { h } from "preact";
import { useState } from "preact/hooks";
import { api } from "../api.js";
import { age, badges, clockTime, seconds, useNow } from "../format.js";
import { access, active, heard, links, notice, recent, tx } from "../state.js";

const html = htm.bind(h);

// idle | linked | receiving | transmitting | error: the card's colour.
function linkTone(link, receiving) {
  const state = tx.value;
  if (state?.current?.link_id === link.id && state.state === "transmitting") return "transmitting";
  if (link.state === "refused" || link.error) return "error";
  if (receiving) return "receiving";
  if (link.state === "linked") return "linked";
  return "idle";
}

function CaptureToggle({ link }) {
  const [busy, setBusy] = useState(false);
  async function toggle(event) {
    const on = event.currentTarget.checked;
    setBusy(true);
    try {
      const changed = await api(`api/links/${encodeURIComponent(link.id)}/capture`, { method: "PUT", body: { on } });
      links.value = links.peek().map((l) => (l.id === link.id ? { ...l, ...changed } : l));
    } catch (error) {
      notice.value = { words: `Could not change capture on ${link.id}: ${error.error}`, at: Date.now() };
    } finally {
      setBusy(false);
    }
  }
  return html`<label class="toggle">
    <input type="checkbox" checked=${link.capture} disabled=${busy} onChange=${toggle} data-test="capture-toggle" />
    Capture
  </label>`;
}

function LinkCard({ link, now }) {
  const streams = Object.values(active.value).filter((s) => s.link === link.id);
  const tone = linkTone(link, streams.length > 0);
  const st = link.status ?? {};
  const last = heard.value[link.id];
  return html`<article class=${"card link " + tone} data-test="link-card" data-link=${link.id} data-state=${link.state}>
    <header>
      <span class="tone-dot"></span>
      <strong class="link-id">${link.id}</strong>
      <span class="state">${link.state}</span>
    </header>
    <div class="facts">
      <span class="mono">${link.host}:${link.port} ${link.module}</span>
      ${st.callsign && html`<span class="mono keep-spaces" data-test="link-callsign">${st.callsign}</span>`}
      ${st.designation && html`<span>${st.designation}</span>`}
      ${st.mode && html`<span class="chip">${st.mode}</span>`}
      <span>heard ${age(last === undefined ? null : now - last)}</span>
      ${st.relinks > 0 && html`<span>${st.relinks} relinks</span>`}
    </div>
    ${link.error && html`<p class="error">${link.error}</p>`}
    ${st.refused_reason && html`<p class="error">${st.refused_reason}</p>`}
    ${st.mode === "conn-fallback" && st.fallback_reason && html`<p class="muted small" data-test="link-fallback">${st.fallback_reason}; linked with CONN</p>`}
    <footer><${CaptureToggle} link=${link} /></footer>
  </article>`;
}

const CELL_TITLES = { missing: "missing", crc_fail: "CRC failed", repeat: "repeat", late: "late", gap: "after a gap" };

function FrameStrip({ cells }) {
  return html`<div class="strip" aria-label="Frames as they arrive">
    ${cells.map(([fn, cls], i) => html`<i key=${i} class=${"cell " + cls} title=${`${fn}: ${CELL_TITLES[cls] ?? cls}`}></i>`)}
  </div>`;
}

function Receiving({ stream }) {
  return html`<article class="card receiving" data-test="receiving-card">
    <header>
      <strong class="mono">${stream.src} → ${stream.dst}</strong>
      <span class="muted">${stream.link}</span>
    </header>
    <div class="facts">
      <span><strong data-test="frames">${stream.frames}</strong> frames</span>
      ${stream.missing > 0 && html`<span class="badge warn">${stream.missing} missing</span>`}
    </div>
    <${FrameStrip} cells=${stream.cells ?? []} />
  </article>`;
}

function ActivityRow({ close }) {
  return html`<li class="activity-row" data-test="activity-row">
    <span class="time mono">${clockTime(close.utc)}</span>
    ${close.recorded && close.id
      ? html`<a class="who mono" href=${"#/recording/" + encodeURIComponent(close.id)}>${close.src} → ${close.dst}</a>`
      : html`<span class="who mono">${close.src} → ${close.dst}</span>`}
    <span class="len">${seconds(close.duration_s)}</span>
    <span class="len">${close.frames} frames</span>
    <span class="badges">
      ${badges(close.counts).map(([kind, words]) => html`<span key=${kind} class=${"badge " + kind}>${words}</span>`)}
      ${!close.recorded && html`<span class="badge plain">not recorded</span>`}
    </span>
  </li>`;
}

export function Live() {
  const now = useNow(1000);
  const open = Object.values(active.value);
  return html`<div class="live">
    ${access.value.public && !access.value.transmit && html`<p class="muted small">Sending is off for this address.</p>`}
    <section class="links" aria-label="Links">
      ${links.value.length === 0 && html`<p class="muted">No links configured.</p>`}
      ${links.value.map((link) => html`<${LinkCard} key=${link.id} link=${link} now=${now} />`)}
    </section>
    ${open.length > 0 &&
    html`<section class="now" aria-label="Receiving now">
      ${open.map((stream) => html`<${Receiving} key=${stream.stream} stream=${stream} />`)}
    </section>`}
    <section class="activity" aria-label="Activity">
      <h2>Activity</h2>
      ${recent.value.length === 0
        ? html`<p class="muted">Nothing heard since this page opened.</p>`
        : html`<ul>
            ${recent.value.map((close) => html`<${ActivityRow} key=${close.stream + close.utc} close=${close} />`)}
          </ul>`}
    </section>
  </div>`;
}
