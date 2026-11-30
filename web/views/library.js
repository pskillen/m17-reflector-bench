// Library: the recordings on disk, newest first, a page of 100 at a time, with filters. A row opens the Recording; tick
// two and Compare opens them side by side. `#/library?compare=<id>` (the Recording's "Compare with…") starts with one
// ticked.
import htm from "htm";
import { signal } from "@preact/signals";
import { h } from "preact";
import { useEffect, useState } from "preact/hooks";
import { api } from "../api.js";
import { badges, dateTime, seconds } from "../format.js";
import { links, recordingEvent } from "../state.js";

const html = htm.bind(h);

export const PAGE = 100;
const EMPTY = { src: "", link: "", since: "", issues: false, ours: false, label: "" };

// Kept for this page's life (not in browser storage), so coming back from a recording finds the same view.
const filters = signal(EMPTY);
const offset = signal(0);
export const picked = signal([]); // up to two recording ids to compare, oldest pick first

// `ids` with `id` ticked or unticked; a third tick drops the oldest.
export function togglePick(ids, id) {
  if (ids.includes(id)) return ids.filter((x) => x !== id);
  return [...ids, id].slice(-2);
}

export function compareHash([a, b]) {
  return `#/compare/${encodeURIComponent(a)}/${encodeURIComponent(b)}`;
}

export function libraryQuery(f, from) {
  const query = new URLSearchParams();
  if (f.src.trim()) query.set("src", f.src.trim());
  if (f.link) query.set("link", f.link);
  if (f.since) query.set("since", f.since);
  if (f.issues) query.set("issues", "true");
  if (f.ours) query.set("ours", "true");
  if (f.label.trim()) query.set("label", f.label.trim());
  query.set("limit", String(PAGE));
  query.set("offset", String(from));
  return query.toString();
}

function setFilter(name, value) {
  filters.value = { ...filters.peek(), [name]: value };
  offset.value = 0;
}

function Filters() {
  const f = filters.value;
  const text = (name) => (event) => setFilter(name, event.currentTarget.value);
  const check = (name) => (event) => setFilter(name, event.currentTarget.checked);
  const linkIds = links.value.map((link) => link.id);
  return html`<form class="filters panel" onSubmit=${(event) => event.preventDefault()} aria-label="Filters">
    <label>Source <input value=${f.src} onInput=${text("src")} placeholder="any" data-test="filter-src" /></label>
    <label
      >Link
      <select value=${f.link} onChange=${text("link")} data-test="filter-link">
        <option value="">any</option>
        ${[...new Set([...linkIds, f.link].filter(Boolean))].map((id) => html`<option key=${id} value=${id}>${id}</option>`)}
      </select>
    </label>
    <label>Since (UTC) <input type="date" value=${f.since} onInput=${text("since")} data-test="filter-since" /></label>
    <label>Label <input value=${f.label} onInput=${text("label")} placeholder="label or tag" data-test="filter-label" /></label>
    <label class="toggle"><input type="checkbox" checked=${f.issues} onChange=${check("issues")} data-test="filter-issues" /> Has issues</label>
    <label class="toggle"><input type="checkbox" checked=${f.ours} onChange=${check("ours")} data-test="filter-ours" /> Sent by us</label>
    ${filters.value !== EMPTY &&
    html`<button type="button" onClick=${() => ((filters.value = EMPTY), (offset.value = 0))}>Clear</button>`}
  </form>`;
}

function CompareBar() {
  const ids = picked.value;
  if (ids.length === 0) return null;
  return html`<div class="compare-bar panel" data-test="compare-bar">
    ${ids.length === 1
      ? html`<span>Tick one more to compare with <span class="mono">${ids[0]}</span>.</span>`
      : html`<button type="button" onClick=${() => (location.hash = compareHash(ids))} data-test="library-compare">
          Compare the two
        </button>`}
    <button type="button" onClick=${() => (picked.value = [])}>Clear</button>
  </div>`;
}

function Row({ card }) {
  const ticked = picked.value.includes(card.id);
  return html`<li class="pickable">
    <label class="pick" title="Compare">
      <input
        type="checkbox"
        checked=${ticked}
        onChange=${() => (picked.value = togglePick(picked.peek(), card.id))}
        aria-label=${`Pick ${card.id} to compare`}
        data-test="library-pick"
      />
    </label>
    <a class="library-row" data-test="library-row" data-id=${card.id} href=${"#/recording/" + encodeURIComponent(card.id)}>
      <span class="time mono">${dateTime(card.started_utc)}</span>
      <span class="who mono">${card.src} → ${card.dst}</span>
      <span class="len">${seconds(card.duration_s)}</span>
      <span class="len">${card.frames ?? 0} frames</span>
      <span class="badges">
        ${card.sent_by && html`<span class="badge sent">sent</span>`}
        ${badges(card.counts).map(([kind, words]) => html`<span key=${kind} class=${"badge " + kind}>${words}</span>`)}
        ${card.label && html`<span class="badge plain label">${card.label}</span>`}
        ${(card.tags ?? []).map((tag) => html`<span key=${"t" + tag} class="badge plain">#${tag}</span>`)}
      </span>
    </a>
  </li>`;
}

export function Library({ query: route } = {}) {
  const start = route?.get?.("compare");
  useEffect(() => {
    if (start) picked.value = [start];
  }, [start]);
  const query = libraryQuery(filters.value, offset.value);
  const changed = recordingEvent.value;
  const [listing, setListing] = useState(null);
  const [error, setError] = useState(null);

  useEffect(() => {
    let gone = false;
    // A short wait, so typing in a filter reads once, and a burst of recording events once.
    const timer = setTimeout(async () => {
      try {
        const got = await api("api/recordings?" + query);
        if (!gone) {
          setListing(got);
          setError(null);
        }
      } catch (failure) {
        if (!gone) setError(failure.error ?? failure.message);
      }
    }, 150);
    return () => {
      gone = true;
      clearTimeout(timer);
    };
  }, [query, changed]);

  const from = listing?.offset ?? 0;
  const rows = listing?.recordings ?? [];
  const total = listing?.total ?? 0;
  return html`<div class="library">
    <${Filters} />
    <${CompareBar} />
    ${error && html`<p class="error">Could not read the recordings: ${error}</p>`}
    ${listing === null && !error && html`<p class="muted">Loading…</p>`}
    ${listing !== null &&
    html`<section class="results" aria-label="Recordings">
      <p class="muted small" data-test="library-total">
        ${total === 0 ? "No recordings." : `${from + 1}–${from + rows.length} of ${total}`}
      </p>
      ${rows.length > 0 &&
      html`<ul class="rows">
        ${rows.map((card) => html`<${Row} key=${card.id} card=${card} />`)}
      </ul>`}
      ${total > PAGE &&
      html`<nav class="pager">
        <button disabled=${from === 0} onClick=${() => (offset.value = Math.max(0, from - PAGE))}>Newer</button>
        <button disabled=${from + PAGE >= total} onClick=${() => (offset.value = from + PAGE)}>Older</button>
      </nav>`}
    </section>`}
  </div>`;
}
