// Recording: one recording in full. Its audio per decoder, a frame strip with one cell per slot (tap one for its
// packets), the LSD, the arrival timing, the report in words, its files, and its label, notes and tags.
// A recording may hold other people's callsigns and voices: nothing here is kept in browser storage or shared.
import htm from "htm";
import { h } from "preact";
import { useEffect, useState } from "preact/hooks";
import { api } from "../api.js";
import { dateTime, recordingFile, seconds } from "../format.js";
import { refusalWords } from "../refusals.js";
import { access, links, notice, recordingEvent, tx } from "../state.js";
import { decodersFound } from "./compare.js";

const html = htm.bind(h);

const FN_MODULUS = 0x8000;
const SLOT_MS = 40;

// What each class means, in words, for the strip's titles, the detail panel and the legend.
export const CLASS_WORDS = {
  ok: "in order",
  wrap: "in order (frame number wrapped)",
  gap: "in order, after missing frames",
  missing: "missing",
  repeat: "repeat",
  late: "late (out of order)",
  conflict: "repeat with a different payload",
  crc_fail: "CRC failed",
  trailer: "added by path",
  auth: "authentication frame",
  sig: "signature frame",
};
const LEGEND = ["ok", "gap", "missing", "repeat", "late", "conflict", "crc_fail", "trailer", "auth"];
// The class a slot shows when more than one packet landed in it: the most worrying.
const RANK = ["ok", "wrap", "gap", "late", "repeat", "crc_fail", "conflict"];

// One cell per slot from the first to the last, `missing` where no packet came; then trailers, auth and sig.
export function stripCells(frames) {
  const bySlot = new Map();
  const extra = [];
  for (const frame of frames) {
    if (frame.slot === null || frame.slot === undefined) {
      extra.push({ key: `p${frame.index}`, fn: frame.fn, cls: frame.cls, packets: [frame] });
    } else {
      if (!bySlot.has(frame.slot)) bySlot.set(frame.slot, []);
      bySlot.get(frame.slot).push(frame);
    }
  }
  const cells = [];
  if (bySlot.size > 0) {
    const slots = [...bySlot.keys()];
    const low = Math.min(...slots);
    const high = Math.max(...slots);
    for (let slot = low; slot <= high; slot++) {
      const packets = bySlot.get(slot) ?? [];
      const cls = packets.length
        ? packets.map((p) => p.cls).reduce((a, b) => (RANK.indexOf(b) > RANK.indexOf(a) ? b : a))
        : "missing";
      cells.push({ key: `s${slot}`, fn: slot % FN_MODULUS, cls, packets });
    }
  }
  return cells.concat(extra);
}

// Echo now: send this recording back at once, marked `ECHO <src>`, through the guard like any send (on the link it
// came from when that link still exists). The guard's refusal is shown in words.
function EchoNow({ card }) {
  const [busy, setBusy] = useState(false);
  const [said, setSaid] = useState(null); // {error: bool, words}
  const link = links.value.find((l) => l.id === card.link);
  async function go() {
    setBusy(true);
    setSaid(null);
    try {
      const body = { clip: "rec:" + card.id, meta_text: `ECHO ${card.src}` };
      if (link) body.link = link.id;
      const info = await api("api/sends", { method: "POST", body });
      setSaid({ error: false, words: `Sending ${info.frames} frames as ECHO ${card.src}.` });
    } catch (failure) {
      const ctx = { module: link?.module, limits: tx.value?.limits ?? {}, host: link?.host };
      const words = failure.refusal ? refusalWords(failure.refusal, ctx, failure.error) : failure.error ?? failure.message;
      setSaid({ error: true, words });
    } finally {
      setBusy(false);
    }
  }
  return html`<button type="button" onClick=${go} disabled=${busy || !access.value.transmit || !card.src} data-test="rec-echo-now">Echo now</button>
    ${said &&
    html`<span class=${said.error ? "error" : "muted"} role=${said.error ? "alert" : "status"} data-test="rec-echo-said">${said.words}
      ${!said.error && html` <a href="#/send">Follow it on Send</a>`}</span>`}`;
}

function Header({ card, report }) {
  return html`<header class="rec-head">
    <h1 class="mono">${card.src} → ${card.dst}</h1>
    <div class="facts">
      <span>${dateTime(card.started_utc)}</span>
      <span>${seconds(card.duration_s)}</span>
      <span class="mono">${card.link ?? ""} ${card.module ?? ""}</span>
      ${card.sent_by && html`<span class="badge sent">sent by this bench</span>`}
      ${card.timing === "synthetic" && html`<span class="chip">imported, no arrival times</span>`}
      ${report.ended_by && html`<span>ended by ${report.ended_by.replace(/_/g, " ")}</span>`}
    </div>
    <p class="muted small mono rec-id">${card.id}</p>
    <p class="row">
      <a href=${"#/send?clip=" + encodeURIComponent("rec:" + card.id)} data-test="rec-send-again">Send again</a>
      <a href=${"#/library?compare=" + encodeURIComponent(card.id)} data-test="rec-compare-with">Compare with…</a>
      <${EchoNow} card=${card} />
    </p>
  </header>`;
}

// With two decoders: how far apart their audio of this recording is (the decoder check).
export function decoderLine(pair) {
  if (pair.snr_db === null || pair.snr_db === undefined) return `Decoders agree exactly (${pair.a}, ${pair.b})`;
  return `Decoders differ by ${pair.max_abs} at most (SNR ${pair.snr_db} dB)`;
}

function DecoderCheck({ id }) {
  const two = decodersFound() >= 2;
  const [pairs, setPairs] = useState(null);
  useEffect(() => {
    if (!two) return undefined;
    let left = false;
    api("api/compare", { method: "POST", body: { a: id, decoders: true } })
      .then((got) => !left && setPairs(got.decoders?.pairs ?? []))
      .catch(() => !left && setPairs([]));
    return () => {
      left = true;
    };
  }, [id, two]);
  if (!two || !pairs?.length) return null;
  return html`<p class="small" data-test="rec-decoders">
    ${decoderLine(pairs[0])} · <a href=${"#/compare/" + encodeURIComponent(id)}>details</a>
  </p>`;
}

function Player({ id, report }) {
  const wav = report.files?.wav ?? {};
  const names = Object.keys(wav);
  const [choice, setChoice] = useState(names[0] ?? null);
  if (names.length === 0) {
    const why = Object.entries(report.decoders ?? {})
      .filter(([, info]) => info?.error)
      .map(([name, info]) => `${name}: ${info.error}`);
    return html`<section class="panel" aria-label="Audio">
      <h2>Audio</h2>
      <p class="muted">No audio: no decoder was available when this was recorded.</p>
      ${why.map((line) => html`<p key=${line} class="muted small">${line}</p>`)}
    </section>`;
  }
  return html`<section class="panel" aria-label="Audio">
    <h2>Audio</h2>
    ${names.length > 1 &&
    html`<div class="switch" role="radiogroup" aria-label="Decoder">
      ${names.map(
        (name) => html`<label key=${name} class="toggle">
          <input type="radio" name="decoder" checked=${name === choice} onChange=${() => setChoice(name)} />
          ${name}
        </label>`,
      )}
    </div>`}
    <audio
      key=${choice}
      controls
      preload="metadata"
      src=${recordingFile(id, wav[choice])}
      data-test="rec-player"
      data-decoder=${choice}
    ></audio>
    <p class="muted small">Decoded by ${choice}${report.decoders?.[choice]?.version ? ` ${report.decoders[choice].version}` : ""}.</p>
    <${DecoderCheck} id=${id} />
  </section>`;
}

function Verdict({ report }) {
  const fr = report.frames ?? {};
  const rows = [
    ["Frames expected", fr.expected],
    ["Received in order", fr.ok],
    ["Missing", (fr.missing ?? []).length],
    ["Repeats", fr.repeats],
    ["Conflicting repeats", fr.conflicts],
    ["Out of order", fr.late],
    ["More than 60 ms late", report.timing?.late_frames],
    ["CRC failed", fr.crc_fail],
    ["Added by path (trailers)", fr.trailer],
    ["LSD changes", fr.lsd_changes],
    ["Packets", report.packets],
  ];
  const whole = report.verdict?.whole;
  return html`<section class="panel" aria-label="Report">
    <h2>Report</h2>
    ${whole
      ? html`<p class="verdict whole" data-test="rec-verdict">Whole</p>`
      : html`<ul class="verdict reasons" data-test="rec-verdict">
          ${(report.verdict?.reasons ?? []).map((reason) => html`<li key=${reason}>${reason}</li>`)}
        </ul>`}
    <dl class="counts">
      ${rows
        .filter(([, value]) => value !== undefined && value !== null)
        .map(([words, value]) => html`<div key=${words}><dt>${words}</dt><dd>${value}</dd></div>`)}
    </dl>
  </section>`;
}

function CellDetail({ cell }) {
  if (!cell) return html`<p class="muted small" data-test="frame-detail">Tap a cell for its packets.</p>`;
  return html`<div class="frame-detail" data-test="frame-detail">
    <p><strong>FN ${cell.fn}</strong>: ${CLASS_WORDS[cell.cls] ?? cell.cls}</p>
    ${cell.packets.length === 0
      ? html`<p class="muted small">No packet arrived for this frame.</p>`
      : html`<ul>
          ${cell.packets.map(
            (p) => html`<li key=${p.index}>
              <span>packet ${p.index + 1}</span>
              <span>${p.t_ms.toFixed(1)} ms</span>
              <span>${CLASS_WORDS[p.cls] ?? p.cls}</span>
              ${p.missing.length > 0 && html`<span>after ${p.missing.length} missing</span>`}
              ${p.lsd_change && html`<span>LSD changed${p.lsd_change_illegal ? " (not allowed here)" : ""}</span>`}
              <code class="hex">${p.payload}</code>
            </li>`,
          )}
        </ul>`}
  </div>`;
}

function FrameStrip({ frames }) {
  const cells = stripCells(frames);
  const [picked, setPicked] = useState(null);
  const cell = cells.find((c) => c.key === picked) ?? null;
  return html`<section class="panel" aria-label="Frames">
    <h2>Frames</h2>
    <div class="rstrip" role="list">
      ${cells.map(
        (c) => html`<button
          key=${c.key}
          role="listitem"
          class=${"rcell " + c.cls + (c.key === picked ? " picked" : "")}
          data-test="frame-cell"
          data-fn=${c.fn}
          data-cls=${c.cls}
          title=${`FN ${c.fn}: ${CLASS_WORDS[c.cls] ?? c.cls}`}
          aria-label=${`FN ${c.fn}: ${CLASS_WORDS[c.cls] ?? c.cls}`}
          onClick=${() => setPicked(c.key === picked ? null : c.key)}
        ></button>`,
      )}
    </div>
    <ul class="legend">
      ${LEGEND.map((cls) => html`<li key=${cls}><i class=${"rcell " + cls}></i>${CLASS_WORDS[cls]}</li>`)}
    </ul>
    <${CellDetail} cell=${cell} />
  </section>`;
}

function Timing({ frames, report }) {
  const ia = report.timing?.interarrival_ms;
  if (!ia) {
    return html`<section class="panel" aria-label="Timing">
      <h2>Timing</h2>
      <p class="muted">No arrival times (an import, or a single packet).</p>
    </section>`;
  }
  const ordered = [...frames].sort((a, b) => a.index - b.index);
  const gaps = ordered.slice(1).map((f, i) => f.t_ms - ordered[i].t_ms);
  const width = 600;
  const height = 120;
  const top = Math.max(2 * SLOT_MS, Math.min(Math.max(...gaps, 0) * 1.1, 400));
  const y = (ms) => height - (Math.min(ms, top) / top) * height;
  const x = (i) => (gaps.length > 1 ? (i / (gaps.length - 1)) * width : width / 2);
  const points = gaps.map((ms, i) => `${x(i).toFixed(1)},${y(ms).toFixed(1)}`).join(" ");
  return html`<section class="panel" aria-label="Timing">
    <h2>Timing</h2>
    <svg class="timing" viewBox=${`0 0 ${width} ${height}`} preserveAspectRatio="none" role="img"
      aria-label="Time between packets, in milliseconds">
      <line class="slot-line" x1="0" x2=${width} y1=${y(SLOT_MS)} y2=${y(SLOT_MS)} />
      <polyline class="gaps" points=${points} />
    </svg>
    <p class="muted small">
      Time between packets, in arrival order; the dashed line is ${SLOT_MS} ms (one frame), the top ${Math.round(top)} ms.
    </p>
    <dl class="counts">
      <div><dt>p50</dt><dd>${ia.p50} ms</dd></div>
      <div><dt>p95</dt><dd>${ia.p95} ms</dd></div>
      <div><dt>max</dt><dd>${ia.max} ms</dd></div>
    </dl>
  </section>`;
}

function metaWords(meta) {
  if (!meta) return "";
  if (meta.kind === "text") return meta.text ? `text: “${meta.text}”` : "text (empty)";
  return meta.hex ? `${meta.kind}: ${meta.hex}` : meta.kind;
}

function Lsd({ report, detail }) {
  const type = report.type;
  const changes = (detail?.lsd ?? []).slice(1);
  const byIndex = new Map((detail?.frames ?? []).map((f) => [f.index, f]));
  return html`<section class="panel" aria-label="Link setup data">
    <h2>LSD</h2>
    ${type &&
    html`<dl class="counts">
      <div><dt>TYPE</dt><dd class="mono">${type.raw}</dd></div>
      <div><dt>Mode</dt><dd>${type.mode}</dd></div>
      <div><dt>Data</dt><dd>${type.data}</dd></div>
      <div><dt>Encryption</dt><dd>${type.encryption}</dd></div>
      <div><dt>CAN</dt><dd>${type.can}</dd></div>
      <div><dt>Signed</dt><dd>${type.signed ? "yes" : "no"}</dd></div>
    </dl>`}
    <p>META ${metaWords(report.meta)}</p>
    ${changes.length === 0
      ? html`<p class="muted small">The LSD did not change.</p>`
      : html`<ul class="lsd-changes">
          ${changes.map((lsd) => {
            const frame = byIndex.get(lsd.index);
            return html`<li key=${lsd.index}>
              FN ${frame?.fn ?? "?"}: <span class="mono">${lsd.src} → ${lsd.dst}</span>, TYPE
              <span class="mono">${lsd.type.raw}</span>, META ${metaWords(lsd.meta)}
              ${frame?.lsd_change_illegal && html`<span class="badge crc">not allowed here</span>`}
            </li>`;
          })}
        </ul>`}
  </section>`;
}

function Files({ id, report }) {
  const files = report.files ?? {};
  const names = [files.packets, files.c2, ...Object.values(files.wav ?? {}), "report.json", "recording.json"];
  return html`<section class="panel" aria-label="Files">
    <h2>Files</h2>
    <ul class="files">
      ${[...new Set(names.filter(Boolean))].map(
        (name) => html`<li key=${name}><a class="mono" href=${recordingFile(id, name)} download=${name}>${name}</a></li>`,
      )}
    </ul>
  </section>`;
}

function Actions({ card, onCard }) {
  const [label, setLabel] = useState(card.label ?? "");
  const [notes, setNotes] = useState(card.notes ?? "");
  const [tags, setTags] = useState((card.tags ?? []).join(", "));
  const [busy, setBusy] = useState(false);
  const [saved, setSaved] = useState(false);
  const [confirming, setConfirming] = useState(false);

  async function save(event) {
    event.preventDefault();
    setBusy(true);
    try {
      const body = {
        label,
        notes,
        tags: tags.split(",").map((t) => t.trim()).filter(Boolean),
      };
      onCard(await api(`api/recordings/${encodeURIComponent(card.id)}`, { method: "PATCH", body }));
      setSaved(true);
    } catch (error) {
      notice.value = { words: `Could not save: ${error.error ?? error.message}`, at: Date.now() };
    } finally {
      setBusy(false);
    }
  }

  async function remove() {
    setBusy(true);
    try {
      await api(`api/recordings/${encodeURIComponent(card.id)}`, { method: "DELETE" });
      location.hash = "#/library";
    } catch (error) {
      notice.value = { words: `Could not delete: ${error.error ?? error.message}`, at: Date.now() };
      setBusy(false);
      setConfirming(false);
    }
  }

  const edit = (set) => (event) => {
    set(event.currentTarget.value);
    setSaved(false);
  };
  return html`<section class="panel" aria-label="Label and delete">
    <h2>Label</h2>
    <form class="label-form" onSubmit=${save}>
      <label>Label <input value=${label} onInput=${edit(setLabel)} data-test="rec-label" maxlength="200" /></label>
      <label>Tags <input value=${tags} onInput=${edit(setTags)} placeholder="comma, separated" data-test="rec-tags" /></label>
      <label>Notes <textarea rows="3" value=${notes} onInput=${edit(setNotes)} data-test="rec-notes"></textarea></label>
      <div class="row">
        <button type="submit" disabled=${busy} data-test="rec-save">Save</button>
        ${saved && html`<span class="muted small" role="status">Saved</span>`}
      </div>
    </form>
    <div class="danger">
      ${confirming
        ? html`<p>Delete this recording and its files? This cannot be undone.</p>
            <div class="row">
              <button class="delete" onClick=${remove} disabled=${busy} data-test="rec-delete-confirm">Delete</button>
              <button onClick=${() => setConfirming(false)} disabled=${busy}>Keep it</button>
            </div>`
        : html`<button class="delete" onClick=${() => setConfirming(true)} data-test="rec-delete">Delete…</button>`}
    </div>
  </section>`;
}

export function Recording({ args = [] }) {
  const id = args[0] ?? "";
  const [rec, setRec] = useState(null); // {card, report}
  const [detail, setDetail] = useState(null); // {frames, lsd}
  const [error, setError] = useState(null);
  const [gone, setGone] = useState(false);
  const event = recordingEvent.value;

  useEffect(() => {
    let left = false;
    (async () => {
      try {
        const path = `api/recordings/${encodeURIComponent(id)}`;
        const [got, frames] = await Promise.all([api(path), api(path + "/frames")]);
        if (!left) {
          setRec(got);
          setDetail(frames);
        }
      } catch (failure) {
        if (!left) {
          if (failure.status === 404) setGone(true);
          else setError(failure.error ?? failure.message);
        }
      }
    })();
    return () => {
      left = true;
    };
  }, [id]);

  useEffect(() => {
    if (!event || event.id !== id) return;
    if (event.type === "recording_deleted") setGone(true);
    else if (event.type === "recording_changed" && event.card) setRec((now) => (now ? { ...now, card: event.card } : now));
  }, [event, id]);

  const back = html`<p><a href="#/library">← Library</a></p>`;
  if (gone) return html`<div class="recording">${back}<p class="muted" data-test="rec-gone">No such recording (deleted?).</p></div>`;
  if (error) return html`<div class="recording">${back}<p class="error">Could not read the recording: ${error}</p></div>`;
  if (!rec) return html`<div class="recording">${back}<p class="muted">Loading…</p></div>`;
  const { card, report } = rec;
  return html`<div class="recording">
    ${back}
    <${Header} card=${card} report=${report} />
    <${Player} id=${id} report=${report} />
    <${Verdict} report=${report} />
    ${detail && html`<${FrameStrip} frames=${detail.frames} />`}
    ${detail && html`<${Timing} frames=${detail.frames} report=${report} />`}
    <${Lsd} report=${report} detail=${detail} />
    <${Files} id=${id} report=${report} />
    <${Actions} key=${card.id} card=${card} onCard=${(next) => setRec((now) => ({ ...now, card: next }))} />
  </div>`;
}
