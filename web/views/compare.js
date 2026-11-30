// Compare: two sides frame by frame (`#/compare/<a>/<b>`), and what the decoders make of a side (`#/compare/<a>`).
// A side is a recording id, `builtin:NAME` or a clip id. Two aligned strips, one column per frame; a tapped column shows
// both payloads in hex with the differing digits marked; an A/B player swaps between the two at the same position.
// Nothing here sends, and nothing is kept in browser storage.
import htm from "htm";
import { h } from "preact";
import { useEffect, useRef, useState } from "preact/hooks";
import { api } from "../api.js";
import { recordingFile } from "../format.js";
import { status } from "../state.js";

const html = htm.bind(h);

const STATUS_WORDS = {
  equal: "the same in both",
  differ: "different",
  missing_a: "missing in A",
  missing_b: "missing in B",
};

// A clip spec (`builtin:NAME`, or a clip id of 8+ hex digits) rather than a recording id.
export function isClip(spec) {
  return spec.startsWith("builtin:") || /^[0-9a-f]{8,64}$/.test(spec);
}

// How many decoders this bench has (from the status), so the decoder check is only asked for when it can run.
export function decodersFound() {
  return (status.value?.decoders ?? []).filter((d) => d.found).length;
}

export function summary(frames) {
  const head = `${frames.matched} of ${frames.expected} frames match`;
  if (frames.first_mismatch === null || frames.first_mismatch === undefined) return head;
  const bits = frames.bit_errors === 1 ? "1 bit error" : `${frames.bit_errors} bit errors`;
  return `${head}; first mismatch at frame ${frames.first_mismatch}, ${bits}`;
}

// The words for one decoder pair: how far apart, or that they agree.
export function decoderWords(pair) {
  if (pair.snr_db === null || pair.snr_db === undefined) return `${pair.a} and ${pair.b} decode it identically`;
  return `${pair.a} and ${pair.b} differ by up to ${pair.max_abs} (SNR ${pair.snr_db} dB)`;
}

// Hex digits of `mine`, with those that differ from `other` marked.
function MarkedHex({ mine, other }) {
  if (!mine) return html`<span class="muted">none</span>`;
  const digits = [...mine].map((digit, i) => {
    const differs = other && other[i] !== digit;
    return differs ? html`<mark key=${i}>${digit}</mark>` : digit;
  });
  return html`<code class="hex">${digits}</code>`;
}

function bitsWords(bits) {
  const total = (bits ?? []).reduce((a, b) => a + b, 0);
  return `${total} bit${total === 1 ? "" : "s"} (${bits[0]} + ${bits[1]})`;
}

function ColumnDetail({ frame }) {
  if (!frame) return html`<p class="muted small" data-test="compare-detail">Tap a column for both payloads.</p>`;
  return html`<div class="frame-detail" data-test="compare-detail">
    <p>
      <strong>Frame ${frame.slot}</strong>: ${STATUS_WORDS[frame.status] ?? frame.status}
      ${frame.status === "differ" && html`, ${bitsWords(frame.bits)}`}
    </p>
    <dl class="payloads">
      <div><dt>A</dt><dd><${MarkedHex} mine=${frame.a} other=${frame.b} /></dd></div>
      <div><dt>B</dt><dd><${MarkedHex} mine=${frame.b} other=${frame.a} /></dd></div>
    </dl>
  </div>`;
}

function cellClass(frame, side) {
  if (frame.status === "equal") return "equal";
  if (frame.status === "differ") return "differ";
  return frame.status === `missing_${side}` ? "missing" : "present";
}

function Strips({ frames }) {
  const [picked, setPicked] = useState(null);
  const frame = frames.frames.find((f) => f.slot === picked) ?? null;
  return html`<section class="panel" aria-label="Frames">
    <h2>Frames</h2>
    <div class="cstrip" role="list">
      <span class="clabels" aria-hidden="true"><span>A</span><span>B</span></span>
      ${frames.frames.map((f) => {
        const total = (f.bits ?? []).reduce((a, b) => a + b, 0);
        const words = `Frame ${f.slot}: ${STATUS_WORDS[f.status]}${f.status === "differ" ? `, ${total} bits` : ""}`;
        return html`<button
          key=${f.slot}
          role="listitem"
          class=${"ccol " + f.status + (f.slot === picked ? " picked" : "")}
          data-test="compare-col"
          data-slot=${f.slot}
          data-status=${f.status}
          title=${words}
          aria-label=${words}
          onClick=${() => setPicked(f.slot === picked ? null : f.slot)}
        >
          <i class=${"ccell " + cellClass(f, "a")}></i>
          <i class=${"ccell " + cellClass(f, "b")}></i>
          ${f.status === "differ" && html`<span class="cbits">${total}</span>`}
        </button>`;
      })}
    </div>
    <ul class="legend">
      <li><i class="ccell equal"></i>the same</li>
      <li><i class="ccell differ"></i>different (bits that differ)</li>
      <li><i class="ccell missing"></i>missing on that side</li>
    </ul>
    <${ColumnDetail} frame=${frame} />
  </section>`;
}

// Where a side's audio is: a recording's first WAV, or a clip's decoded preview. `null` when there is none.
async function audioOf(spec) {
  if (isClip(spec)) return decodersFound() > 0 ? `api/clips/${encodeURIComponent(spec)}/preview.wav` : null;
  const id = spec.replace(/^rec:/, "");
  const { report } = await api(`api/recordings/${encodeURIComponent(id)}`);
  const wav = Object.values(report.files?.wav ?? {});
  return wav.length ? recordingFile(id, wav[0]) : null;
}

// Two <audio> elements; one button swaps to the other at the same position.
function AbPlayer({ a, b }) {
  const [urls, setUrls] = useState(null); // {a, b}
  const [current, setCurrent] = useState("a");
  const refs = { a: useRef(null), b: useRef(null) };

  useEffect(() => {
    let left = false;
    Promise.all([audioOf(a).catch(() => null), audioOf(b).catch(() => null)]).then(([ua, ub]) => {
      if (!left) setUrls({ a: ua, b: ub });
    });
    return () => {
      left = true;
    };
  }, [a, b]);

  if (!urls) return null;
  if (!urls.a || !urls.b) {
    return html`<section class="panel" aria-label="Listen">
      <h2>Listen</h2>
      <p class="muted">No A/B audio: ${!urls.a && !urls.b ? "neither side has" : urls.a ? "B has" : "A has"} a WAV (no decoder?).</p>
    </section>`;
  }
  function swap() {
    const other = current === "a" ? "b" : "a";
    const from = refs[current].current;
    const to = refs[other].current;
    if (from && to) {
      const playing = !from.paused;
      to.currentTime = Math.min(from.currentTime, Number.isFinite(to.duration) ? to.duration : from.currentTime);
      from.pause();
      if (playing) to.play().catch(() => {});
    }
    setCurrent(other);
  }
  return html`<section class="panel" aria-label="Listen">
    <h2>Listen</h2>
    ${["a", "b"].map(
      (side) => html`<audio
        key=${side}
        ref=${refs[side]}
        controls
        hidden=${side !== current}
        preload="metadata"
        src=${urls[side]}
        data-test=${"ab-" + side}
      ></audio>`,
    )}
    <p class="row">
      <span>Listening to <strong data-test="ab-current">${current.toUpperCase()}</strong></span>
      <button type="button" onClick=${swap} data-test="ab-swap">Switch to ${current === "a" ? "B" : "A"}</button>
    </p>
  </section>`;
}

function Decoders({ block }) {
  return html`<section class="panel" aria-label="Decoders">
    <h2>Decoders</h2>
    <ul class="plain" data-test="compare-decoders">
      ${block.pairs.map((pair) => html`<li key=${pair.a + pair.b}>${decoderWords(pair)}</li>`)}
    </ul>
    <p class="muted small">
      The same bits through each decoder, compared sample by sample over ${block.pairs[0]?.samples ?? 0} samples.
    </p>
  </section>`;
}

function sideLink(spec) {
  if (isClip(spec)) return html`<span class="mono">${spec}</span>`;
  const id = spec.replace(/^rec:/, "");
  return html`<a class="mono" href=${"#/recording/" + encodeURIComponent(id)}>${id}</a>`;
}

export function Compare({ args = [] }) {
  const [a, b] = args;
  const [align, setAlign] = useState("fn");
  const [trailers, setTrailers] = useState(false);
  const [result, setResult] = useState(null);
  const [error, setError] = useState(null);
  const wantDecoders = !b || decodersFound() >= 2;

  useEffect(() => {
    if (!a) return undefined;
    let left = false;
    const body = { a, align, include_trailers: trailers, payloads: true, decoders: wantDecoders };
    if (b) body.b = b;
    api("api/compare", { method: "POST", body })
      .then((got) => {
        if (!left) {
          setResult(got);
          setError(null);
        }
      })
      .catch((failure) => {
        if (!left) setError(failure.error ?? failure.message);
      });
    return () => {
      left = true;
    };
  }, [a, b, align, trailers, wantDecoders]);

  const back = html`<p><a href="#/library">← Library</a></p>`;
  if (!a) {
    return html`<div class="compare">${back}<p class="muted">Pick two recordings in the Library to compare.</p></div>`;
  }
  const frames = result?.frames;
  return html`<div class="compare">
    ${back}
    <header class="rec-head">
      <h1>Compare</h1>
      <p class="facts"><span>A ${sideLink(a)}</span>${b && html`<span>B ${sideLink(b)}</span>`}</p>
    </header>
    ${error && html`<p class="error" role="alert" data-test="compare-error">${error}</p>`}
    ${!result && !error && html`<p class="muted">Comparing…</p>`}
    ${b &&
    html`<form class="compare-options panel" onSubmit=${(event) => event.preventDefault()} aria-label="Options">
      <div class="compare-options" role="radiogroup" aria-label="Align">
        <label class="toggle"><input type="radio" name="align" checked=${align === "fn"} onChange=${() => setAlign("fn")} data-test="align-fn" /> By frame number</label>
        <label class="toggle"><input type="radio" name="align" checked=${align === "auto"} onChange=${() => setAlign("auto")} data-test="align-auto" /> Find the offset</label>
      </div>
      <label class="toggle"><input type="checkbox" checked=${trailers} onChange=${(e) => setTrailers(e.currentTarget.checked)} data-test="compare-trailers" /> Include trailers</label>
    </form>`}
    ${frames &&
    html`<p class=${"verdict " + (frames.whole && frames.first_mismatch === null ? "whole" : "differs")} data-test="compare-summary">
      ${summary(frames)}${frames.offset ? html`<span class="muted"> (B shifted by ${frames.offset})</span>` : ""}
    </p>`}
    ${frames && html`<${Strips} key=${align + trailers} frames=${frames} />`}
    ${b && html`<${AbPlayer} a=${a} b=${b} />`}
    ${result?.decoders && html`<${Decoders} block=${result.decoders} />`}
  </div>`;
}
