// Send: pick a clip (built-in, stored, uploaded, or made from a recording), hear it, choose the link, arm and send.
// The page only calls the guarded API (`api/tx/arm`, `api/sends`); every refusal is the guard's or the public URL's,
// shown in plain words from refusals.js. Send stays pressable while disarmed so the guard's own refusal is what the
// page shows. `#/send?clip=<spec>` preselects a clip.
import htm from "htm";
import { h } from "preact";
import { useEffect, useState } from "preact/hooks";
import { api } from "../api.js";
import { dateTime, seconds, useNow } from "../format.js";
import { refusalWords } from "../refusals.js";
import { access, armedUntil, lastSend, links, status, tx } from "../state.js";
import { act } from "./shell.js";

const html = htm.bind(h);

export const META_BYTES = 52;
const BUILTIN_PREFIX = "builtin:";

// The spec `api/sends` takes for a clip card: `builtin:NAME` for a built-in, else its id.
export function clipSpec(card) {
  return card.kind === "builtin" ? card.source : card.id;
}

export function utf8Length(text) {
  return new TextEncoder().encode(text).length;
}

function clipLabel(card) {
  return `${card.name} (${seconds(card.duration_s)})`;
}

// POST the raw file to api/clips; `onProgress(fraction)` while it uploads. Resolves to the card; rejects with words.
function upload(file, onProgress) {
  return new Promise((resolve, reject) => {
    const request = new XMLHttpRequest();
    request.open("POST", "api/clips?name=" + encodeURIComponent(file.name));
    request.setRequestHeader("Content-Type", "application/octet-stream");
    request.setRequestHeader("Accept", "application/json");
    request.upload.addEventListener("progress", (event) => {
      if (event.lengthComputable) onProgress(event.loaded / event.total);
    });
    request.addEventListener("load", () => {
      let data = null;
      try {
        data = JSON.parse(request.responseText);
      } catch {
        data = null;
      }
      if (request.status === 201) resolve(data);
      else reject(new Error(data?.error ?? `HTTP ${request.status}`));
    });
    request.addEventListener("error", () => reject(new Error("the bench did not answer")));
    request.send(file);
  });
}

function ClipPicker({ clip, setClip }) {
  const [clips, setClips] = useState(null);
  const [error, setError] = useState(null);
  const [progress, setProgress] = useState(null);
  const [recordings, setRecordings] = useState(null);
  const [recording, setRecording] = useState("");
  const [busy, setBusy] = useState(false);

  async function load() {
    try {
      setClips((await api("api/clips")).clips);
    } catch (failure) {
      setError(`Could not read the clips: ${failure.error ?? failure.message}`);
    }
  }
  useEffect(() => {
    load();
  }, []);

  async function onFile(event) {
    const file = event.currentTarget.files?.[0];
    event.currentTarget.value = "";
    if (!file) return;
    setError(null);
    setProgress(0);
    try {
      const card = await upload(file, setProgress);
      await load();
      setClip(clipSpec(card));
    } catch (failure) {
      setError(`Could not upload ${file.name}: ${failure.message}`);
    } finally {
      setProgress(null);
    }
  }

  async function openLibrary() {
    try {
      setRecordings((await api("api/recordings?limit=50")).recordings);
    } catch (failure) {
      setError(`Could not read the recordings: ${failure.error ?? failure.message}`);
    }
  }

  async function fromRecording() {
    if (!recording) return;
    setBusy(true);
    setError(null);
    try {
      const card = await api("api/clips/from-recording", { method: "POST", body: { recording, gaps: "skip" } });
      await load();
      setClip(clipSpec(card));
      setRecordings(null);
    } catch (failure) {
      setError(`Could not make a clip of that recording: ${failure.error ?? failure.message}`);
    } finally {
      setBusy(false);
    }
  }

  const builtins = (clips ?? []).filter((card) => card.kind === "builtin");
  const stored = (clips ?? []).filter((card) => card.kind !== "builtin");
  const known = (clips ?? []).some((card) => clipSpec(card) === clip);
  const decoders = (status.value?.decoders ?? []).some((d) => d.found);
  return html`<section class="panel send-clip" aria-label="Clip">
    <h2>Clip</h2>
    <label
      >Clip
      <select value=${clip} onChange=${(event) => setClip(event.currentTarget.value)} data-test="send-clip">
        ${!clip && html`<option value="">choose a clip</option>`}
        ${clip && !known && html`<option value=${clip}>${clip.startsWith("rec:") ? `Recording ${clip.slice(4)}` : clip}</option>`}
        <optgroup label="Built-in">
          ${builtins.map((card) => html`<option key=${card.id} value=${clipSpec(card)}>${clipLabel(card)}</option>`)}
        </optgroup>
        ${stored.length > 0 &&
        html`<optgroup label="Stored">
          ${stored.map((card) => html`<option key=${card.id} value=${clipSpec(card)}>${clipLabel(card)}</option>`)}
        </optgroup>`}
      </select>
    </label>
    ${clip &&
    (decoders
      ? html`<audio
          controls
          preload="none"
          src=${"api/clips/" + encodeURIComponent(clip) + "/preview.wav"}
          data-test="send-preview"
        ></audio>`
      : html`<p class="muted small" data-test="send-preview">No decoder, so no preview: see <code>m17bench decoders</code>.</p>`)}
    <div class="row">
      <label class="upload"
        >Upload a .wav, .c2 or .bin
        <input type="file" accept=".wav,.c2,.bin" onChange=${onFile} disabled=${progress !== null} data-test="send-upload" />
      </label>
      ${progress !== null && html`<progress value=${progress} max="1">${Math.round(progress * 100)}%</progress>`}
      ${recordings === null && html`<button type="button" onClick=${openLibrary}>From the library…</button>`}
    </div>
    ${recordings !== null &&
    html`<div class="row">
      <select value=${recording} onChange=${(event) => setRecording(event.currentTarget.value)} aria-label="Recording">
        <option value="">choose a recording</option>
        ${recordings.map(
          (card) =>
            html`<option key=${card.id} value=${card.id}>
              ${dateTime(card.started_utc)} ${card.src} → ${card.dst} (${seconds(card.duration_s)})
            </option>`,
        )}
      </select>
      <button type="button" onClick=${fromRecording} disabled=${!recording || busy}>Make a clip</button>
      <button type="button" onClick=${() => setRecordings(null)}>Cancel</button>
    </div>`}
    ${error && html`<p class="error">${error}</p>`}
  </section>`;
}

function Progress({ limits }) {
  const send = lastSend.value;
  const state = tx.value;
  const now = useNow(500);
  if (!send) return null;
  const done = send.finished;
  const elapsed = ((done?.at ?? now) - send.at) / 1000;
  let words;
  if (done) {
    words = done.outcome;
    if (done.refusal) words += `: ${refusalWords(done.refusal, { module: send.module, limits }, done.error)}`;
    else if (done.error) words += `: ${done.error}`;
  } else if (state?.state === "waiting_for_module") {
    words = `waiting for ${send.module} to be quiet (up to ${limits?.busy_wait_s ?? 10} s)`;
  } else {
    words = "sending";
  }
  const sent = !done && state?.current ? `${state.current.sent} of ${send.frames} frames` : `${send.frames} frames`;
  return html`<section class="panel" aria-label="Progress" data-test="send-progress" data-outcome=${done?.outcome ?? ""}>
    <h2>This send</h2>
    <p class="mono">${send.src} → ${send.dst ?? send.module} on ${send.link}</p>
    <p>${sent}, ${send.passes > 1 ? `${send.passes} passes, ` : ""}${elapsed.toFixed(0)} s: <strong>${words}</strong></p>
    ${(done?.recordings ?? []).map(
      (id) => html`<p key=${id}><a href=${"#/recording/" + encodeURIComponent(id)}>What we sent: ${id}</a></p>`,
    )}
  </section>`;
}

// POST api/tx/arm: `minutes` ("" for the default) and `publicOk` (hosts acknowledged as outside the LAN, or null).
// Throws the ApiError (with `refusal`) the guard answers.
export async function armSending({ minutes = "", publicOk = null } = {}) {
  const body = {};
  if (minutes !== "") body.minutes = Number(minutes);
  if (publicOk?.length) body.public_ok = publicOk;
  return api("api/tx/arm", { method: "POST", body });
}

// The arm block, shared by Send and Echo: "Armed: n min left" and Disarm, or Minutes and Arm. `minutes` and
// `setMinutes` are optional (the block keeps its own otherwise); `publicOk` goes with the arm; `onRefuse(failure)`
// hears a refusal, `onArmed()` a success. `prefix` names the data-test attributes (`<prefix>-arm`, `<prefix>-disarm`).
export function ArmControl({
  prefix = "send",
  minutes: givenMinutes,
  setMinutes: setGivenMinutes,
  publicOk = null,
  onRefuse = () => {},
  onArmed = () => {},
}) {
  const [ownMinutes, setOwnMinutes] = useState("");
  const minutes = givenMinutes ?? ownMinutes;
  const setMinutes = setGivenMinutes ?? setOwnMinutes;
  const [busy, setBusy] = useState(false);
  const now = useNow(1000);
  const state = tx.value;
  const limits = state?.limits ?? {};
  const armed = Boolean(state?.armed);
  const left = armed ? Math.max(0, Math.ceil(((armedUntil.value ?? now) - now) / 60000)) : 0;

  async function arm() {
    setBusy(true);
    try {
      await armSending({ minutes, publicOk });
      onArmed();
    } catch (failure) {
      onRefuse(failure);
    } finally {
      setBusy(false);
    }
  }

  return armed
    ? html`<span><strong>Armed</strong>: ${left} min left</span>
        <button type="button" onClick=${() => act("api/tx/disarm", "Could not disarm")} data-test=${prefix + "-disarm"}>Disarm</button>`
    : html`<label
          >Minutes
          <input type="number" min="1" max="240" value=${minutes} placeholder=${String(limits.arm_minutes ?? "")} onInput=${(event) => setMinutes(event.currentTarget.value)} />
        </label>
        <button type="button" onClick=${arm} disabled=${busy || !access.value.transmit} data-test=${prefix + "-arm"}>Arm</button>`;
}

function Recent() {
  const rows = tx.value?.recent ?? [];
  if (!rows.length) return null;
  return html`<section class="panel" aria-label="Recent sends">
    <h2>Recent sends</h2>
    <ul class="rows">
      ${rows.map(
        (row) => html`<li key=${row.send} class="row">
          <span class="mono">${dateTime(row.started_utc)}</span>
          <span class="mono">${row.src} → ${row.dst ?? row.module}</span>
          <span>${seconds(row.duration_s)}</span>
          <span class=${"badge " + (row.outcome === "done" ? "sent" : "plain")}>${row.outcome}</span>
          ${row.origin !== "api" && html`<span class="badge plain">${row.origin}</span>`}
          ${(row.recordings ?? []).map((id) => html`<a key=${id} href=${"#/recording/" + encodeURIComponent(id)}>recording</a>`)}
        </li>`,
      )}
    </ul>
  </section>`;
}

export function Send({ query = new URLSearchParams() }) {
  const [clip, setClip] = useState(query.get("clip") ?? `${BUILTIN_PREFIX}test_transmission`);
  const linkList = links.value;
  const [linkId, setLinkId] = useState("");
  const [dst, setDst] = useState("");
  const [repeat, setRepeat] = useState(1);
  const [gap, setGap] = useState("");
  const [meta, setMeta] = useState("");
  const [minutes, setMinutes] = useState("");
  const [refusal, setRefusal] = useState(null); // {code, words}
  const [ack, setAck] = useState(null); // the host a public_unacknowledged refusal named, once seen
  const [acked, setAcked] = useState(false);
  const [busy, setBusy] = useState(false);

  const state = tx.value;
  const limits = state?.limits ?? {};
  const canSend = access.value.transmit;
  const link = linkList.find((l) => l.id === linkId) ?? (linkList.length === 1 ? linkList[0] : null);
  const ctx = { module: link?.module, limits, host: link?.host };
  const publicOk = acked && ack ? [ack] : null;
  const metaBytes = utf8Length(meta);
  const spacing = limits.spacing_s ?? 5;

  function refuse(failure) {
    const code = failure.refusal ?? null;
    if (code === "public_unacknowledged") setAck(link?.host ?? null);
    setRefusal({ code, words: code ? refusalWords(code, ctx, failure.error) : failure.error ?? failure.message });
  }

  async function send() {
    setBusy(true);
    setRefusal(null);
    try {
      if (acked && ack && !(state?.public_ok ?? []).includes(ack)) {
        // The acknowledgement goes to the guard with an arm, which saves the host to tx.public_ok.
        await armSending({ minutes, publicOk });
      }
      const body = { clip, repeat: Number(repeat) || 1 };
      if (link) body.link = link.id;
      if (dst.trim()) body.dst = dst.trim();
      if (gap !== "") body.gap_s = Number(gap);
      if (meta) body.meta_text = meta;
      await api("api/sends", { method: "POST", body });
    } catch (failure) {
      refuse(failure);
    } finally {
      setBusy(false);
    }
  }

  return html`<div class="send">
    <${ClipPicker} clip=${clip} setClip=${setClip} />

    <section class="panel" aria-label="Target">
      <h2>Target</h2>
      <div class="filters">
        <label
          >Link
          <select value=${link?.id ?? ""} onChange=${(event) => setLinkId(event.currentTarget.value)} data-test="send-link">
            ${!link && html`<option value="">choose a link</option>`}
            ${linkList.map((l) => html`<option key=${l.id} value=${l.id}>${l.id}</option>`)}
          </select>
        </label>
        <span class="muted">${link ? `module ${link.module} on ${link.host} (${link.state})` : ""}</span>
        <label
          >Repeat
          <input type="number" min="1" max="10" value=${repeat} onInput=${(event) => setRepeat(event.currentTarget.value)} data-test="send-repeat" />
        </label>
        <label
          >Gap (s)
          <input type="number" min=${spacing} step="0.5" value=${gap} placeholder=${String(spacing)} onInput=${(event) => setGap(event.currentTarget.value)} />
        </label>
        <span class="muted small">at least ${spacing} s between passes</span>
      </div>
      <details>
        <summary>Advanced</summary>
        <div class="filters">
          <label
            >DST
            <input value=${dst} onInput=${(event) => setDst(event.currentTarget.value)} placeholder="the reflector module" data-test="send-dst" />
          </label>
          <label
            >META text
            <input value=${meta} onInput=${(event) => setMeta(event.currentTarget.value)} data-test="send-meta" />
          </label>
          <span class=${metaBytes > META_BYTES ? "error small" : "muted small"}>${metaBytes} / ${META_BYTES} bytes</span>
        </div>
      </details>
    </section>

    <section class="panel" aria-label="Arm and send">
      <h2>Arm and send</h2>
      <p>
        SRC:
        ${state?.callsign
          ? html` <strong class="mono" data-test="send-src">${state.callsign}</strong>`
          : html` <span class="error" data-test="send-src">set a callsign in Settings</span>`}
      </p>
      ${!canSend && html`<p class="error" data-test="send-public">${refusalWords("public_transmit")}</p>`}
      <div class="row">
        <${ArmControl}
          minutes=${minutes}
          setMinutes=${setMinutes}
          publicOk=${publicOk}
          onRefuse=${refuse}
          onArmed=${() => setRefusal(null)}
        />
        <button
          type="button"
          class="primary"
          onClick=${send}
          disabled=${busy || !canSend || !clip || metaBytes > META_BYTES}
          data-test="send-go"
        >
          Send
        </button>
      </div>
      ${ack &&
      html`<label class="toggle">
        <input type="checkbox" checked=${acked} onChange=${(event) => setAcked(event.currentTarget.checked)} data-test="send-public-ok" />
        I mean to send to ${ack}, a reflector outside this LAN (saved to tx.public_ok)
      </label>`}
      ${refusal && html`<p class="error" role="alert" data-test="send-refusal" data-code=${refusal.code ?? ""}>${refusal.words}</p>`}
    </section>

    <${Progress} limits=${limits} />
    <${Recent} />
  </div>`;
}
