// Settings: the operator callsign and link suffix, the links, the transmit limits, capture limits and pruning, the
// decoders, and access (pairing link, token rotation, the CA certificate, the public URL). Operator, limits and
// capture are one `PUT api/settings` each (refused while armed: "disarm first"); links use the link routes. Every
// change re-reads the status so the other screens follow.
import htm from "htm";
import { h } from "preact";
import { useEffect, useState } from "preact/hooks";
import { api } from "../api.js";
import { access, applyStatus, gatewaySignIn, links, notice, paired, status } from "../state.js";

const html = htm.bind(h);

const LINK_CALL_BASE = 8; // the callsign is padded to eight characters, then the suffix

// The link callsign the reflector sees: `N0CALL` + `C` -> `N0CALL  C`.
export function linkCallsign(call, suffix) {
  const base = (call ?? "").trim().toUpperCase();
  const tail = (suffix ?? "").trim().toUpperCase();
  if (!base || !tail) return "";
  return base.padEnd(LINK_CALL_BASE) + tail;
}

// Callsigns typed into one box, separated by commas or spaces.
export function callList(text) {
  return [...new Set(text.split(/[\s,]+/).map((s) => s.trim().toUpperCase()).filter(Boolean))];
}

// A number box's value: null when empty (no limit), else the number (NaN when it is not one).
export function optionalNumber(text) {
  const trimmed = String(text ?? "").trim();
  return trimmed === "" ? null : Number(trimmed);
}

const LIMIT_WORDS = {
  spacing_s: (v) => `At least ${v} s between sends.`,
  duty_fraction: (v, all) => `At most ${Math.round(v * 100)}% of any ${Math.round(all.duty_window_s / 60)} minutes on air.`,
  max_per_hour: (v) => `At most ${v} sends an hour.`,
  busy_quiet_s: (v) => `The module must be quiet for ${v} s before a send starts.`,
  busy_wait_s: (v) => `A send waits up to ${v} s for a busy module, then gives up.`,
};

async function refresh() {
  try {
    applyStatus(await api("api/status"));
  } catch {
    // a 401 shows the not-paired panel; anything else the socket's next status corrects
  }
}

function words(failure) {
  return failure.error ?? failure.message;
}

function Saved({ shown }) {
  return shown ? html`<span class="muted small" role="status">Saved</span>` : null;
}

function Operator({ settings, onSettings }) {
  const [call, setCall] = useState(settings.operator_callsign ?? "");
  const [suffix, setSuffix] = useState(settings.link_suffix ?? "B");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const [saved, setSaved] = useState(false);
  async function save(event) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      onSettings(await api("api/settings", { method: "PUT", body: { operator_callsign: call, link_suffix: suffix } }));
      setSaved(true);
      await refresh();
    } catch (failure) {
      setError(words(failure));
    } finally {
      setBusy(false);
    }
  }
  const edit = (set) => (event) => {
    set(event.currentTarget.value);
    setSaved(false);
  };
  const sent = linkCallsign(call, suffix);
  return html`<section class="panel" aria-label="Operator">
    <h2>Operator</h2>
    <form onSubmit=${save}>
      <div class="filters">
        <label>Callsign <input value=${call} onInput=${edit(setCall)} autocapitalize="characters" data-test="settings-callsign" /></label>
        <label>Link suffix <input value=${suffix} onInput=${edit(setSuffix)} maxlength="1" class="narrow" data-test="settings-suffix" /></label>
        <button type="submit" disabled=${busy} data-test="settings-save">Save</button>
        <${Saved} shown=${saved} />
      </div>
      <p class="muted small">
        Links as <span class="mono keep-spaces" data-test="settings-link-call">${sent || "?"}</span>. Saving a new callsign
        or suffix relinks every running link.
      </p>
      ${error && html`<p class="error" role="alert" data-test="settings-operator-error">${error}</p>`}
    </form>
  </section>`;
}

function LinkRow({ link }) {
  const [editing, setEditing] = useState(false);
  const [module, setModule] = useState(link.module);
  const [confirming, setConfirming] = useState(false);
  const [busy, setBusy] = useState(false);
  const path = `api/links/${encodeURIComponent(link.id)}`;

  async function call(method, suffix = "", body) {
    setBusy(true);
    try {
      await api(path + suffix, { method, body });
      await refresh();
      return true;
    } catch (failure) {
      notice.value = { words: `${link.id}: ${words(failure)}`, at: Date.now() };
      return false;
    } finally {
      setBusy(false);
    }
  }
  const flag = (key) => (event) => call("PUT", "", { [key]: event.currentTarget.checked });
  async function saveModule(event) {
    event.preventDefault();
    if (await call("PUT", "", { module })) setEditing(false);
  }

  return html`<li class="link-row" data-test="link-row" data-link=${link.id}>
    <div class="row">
      <strong>${link.id}</strong>
      <span class="mono">${link.host}:${link.port}</span>
      <span class="chip">module ${link.module}</span>
      <span class="muted">${link.state}</span>
    </div>
    <div class="row">
      <label class="toggle"><input type="checkbox" checked=${link.enabled} disabled=${busy} onChange=${flag("enabled")} /> Enabled</label>
      <label class="toggle"><input type="checkbox" checked=${link.capture} disabled=${busy} onChange=${flag("capture")} /> Capture</label>
      <label class="toggle" title="send CONN when the reflector refuses LSTN"
        ><input type="checkbox" checked=${link.lstn_fallback} disabled=${busy} onChange=${flag("lstn_fallback")} /> Listen fallback</label
      >
    </div>
    ${editing &&
    html`<form class="row" onSubmit=${saveModule}>
      <label>Module <input value=${module} onInput=${(e) => setModule(e.currentTarget.value)} maxlength="1" class="narrow" /></label>
      <button type="submit" disabled=${busy}>Save</button>
      <button type="button" onClick=${() => setEditing(false)}>Cancel</button>
    </form>`}
    <div class="row">
      ${!editing && html`<button type="button" onClick=${() => setEditing(true)} disabled=${busy}>Edit</button>`}
      ${link.running
        ? html`<button type="button" onClick=${() => call("POST", "/down")} disabled=${busy}>Stop</button>`
        : html`<button type="button" onClick=${() => call("POST", "/up")} disabled=${busy}>Start</button>`}
      ${confirming
        ? html`<span>Remove ${link.id}?</span>
            <button class="delete" onClick=${() => call("DELETE")} disabled=${busy} data-test="link-remove-confirm">Remove</button>
            <button onClick=${() => setConfirming(false)} disabled=${busy}>Keep it</button>`
        : html`<button class="delete" onClick=${() => setConfirming(true)} disabled=${busy} data-test="link-remove">Remove…</button>`}
    </div>
    ${link.error && html`<p class="error">${link.error}</p>`}
  </li>`;
}

function AddLink() {
  const [host, setHost] = useState("");
  const [port, setPort] = useState("17000");
  const [module, setModule] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  async function add(event) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await api("api/links", { method: "POST", body: { host: host.trim(), port: Number(port), module: module.trim() } });
      setHost("");
      setModule("");
      await refresh();
    } catch (failure) {
      setError(words(failure));
    } finally {
      setBusy(false);
    }
  }
  return html`<form onSubmit=${add} aria-label="Add a link">
    <h3>Add a link</h3>
    <div class="filters">
      <label>Reflector host <input value=${host} onInput=${(e) => setHost(e.currentTarget.value)} placeholder="reflector.example.org" data-test="link-host" /></label>
      <label>Port <input type="number" min="1" max="65535" value=${port} onInput=${(e) => setPort(e.currentTarget.value)} class="narrow" data-test="link-port" /></label>
      <label>Module <input value=${module} onInput=${(e) => setModule(e.currentTarget.value)} maxlength="1" class="narrow" data-test="link-module" /></label>
      <button type="submit" disabled=${busy || !host.trim() || !module.trim()} data-test="link-add">Add link</button>
    </div>
    ${error && html`<p class="error" role="alert">${error}</p>`}
  </form>`;
}

function Links() {
  return html`<section class="panel" aria-label="Links">
    <h2>Links</h2>
    ${links.value.length === 0 && html`<p class="muted">No links yet: add one below.</p>`}
    <ul class="rows link-rows">
      ${links.value.map((link) => html`<${LinkRow} key=${link.id} link=${link} />`)}
    </ul>
    <${AddLink} />
  </section>`;
}

function Limits({ settings, onSettings }) {
  const [arm, setArm] = useState(String(settings.tx.arm_minutes));
  const [maxStream, setMaxStream] = useState(String(settings.tx.max_stream_s));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const [saved, setSaved] = useState(null);
  async function save(event) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const body = { tx: { arm_minutes: Number(arm), max_stream_s: Number(maxStream) } };
      const next = await api("api/settings", { method: "PUT", body });
      onSettings(next);
      setSaved(next.notes?.length ? next.notes.join(" ") : "Saved");
      await refresh();
    } catch (failure) {
      setError(words(failure));
    } finally {
      setBusy(false);
    }
  }
  const fixed = settings.limits ?? {};
  return html`<section class="panel" aria-label="Limits">
    <h2>Limits</h2>
    <form onSubmit=${save}>
      <div class="filters">
        <label>Arm for (minutes) <input type="number" min="1" max="240" value=${arm} onInput=${(e) => setArm(e.currentTarget.value)} data-test="settings-arm-minutes" /></label>
        <label>Longest send (s) <input type="number" min="1" max="120" value=${maxStream} onInput=${(e) => setMaxStream(e.currentTarget.value)} data-test="settings-max-stream" /></label>
        <button type="submit" disabled=${busy}>Save</button>
        ${saved && html`<span class="muted small" role="status">${saved}</span>`}
      </div>
      ${error && html`<p class="error" role="alert">${error}</p>`}
    </form>
    <p class="muted small">Fixed, for every send:</p>
    <ul class="small fixed-limits" data-test="settings-fixed-limits">
      ${Object.entries(LIMIT_WORDS)
        .filter(([key]) => typeof fixed[key] === "number")
        .map(([key, say]) => html`<li key=${key}>${say(fixed[key], fixed)}</li>`)}
    </ul>
  </section>`;
}

function Capture({ settings, onSettings }) {
  const capture = settings.capture;
  const [sources, setSources] = useState((capture.only_sources ?? []).join(", "));
  const [days, setDays] = useState(capture.retention_days ?? "");
  const [gb, setGb] = useState(capture.max_gb ?? "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const [saved, setSaved] = useState(false);
  const [dryRun, setDryRun] = useState(null); // the recordings a prune would delete
  const [pruned, setPruned] = useState(null);

  async function save(event) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const body = { capture: { only_sources: callList(sources), retention_days: optionalNumber(days), max_gb: optionalNumber(gb) } };
      onSettings(await api("api/settings", { method: "PUT", body }));
      setSaved(true);
      setDryRun(null);
    } catch (failure) {
      setError(words(failure));
    } finally {
      setBusy(false);
    }
  }
  async function prune(dry) {
    setBusy(true);
    setError(null);
    try {
      const result = await api("api/recordings/prune", { method: "POST", body: { dry_run: dry } });
      if (dry) {
        setDryRun(result.removed);
        setPruned(null);
      } else {
        setDryRun(null);
        setPruned(result.removed.length);
      }
    } catch (failure) {
      setError(words(failure));
    } finally {
      setBusy(false);
    }
  }
  const edit = (set) => (event) => {
    set(event.currentTarget.value);
    setSaved(false);
  };
  return html`<section class="panel" aria-label="Capture">
    <h2>Capture</h2>
    <form onSubmit=${save}>
      <div class="filters">
        <label class="wide">Record only these sources <input value=${sources} onInput=${edit(setSources)} placeholder="every source" data-test="settings-only-sources" /></label>
        <label>Keep for (days) <input type="number" min="0" step="1" value=${days} onInput=${edit(setDays)} placeholder="for ever" data-test="settings-retention" /></label>
        <label>Keep at most (GB) <input type="number" min="0" step="0.1" value=${gb} onInput=${edit(setGb)} placeholder="no limit" data-test="settings-max-gb" /></label>
        <button type="submit" disabled=${busy}>Save</button>
        <${Saved} shown=${saved} />
      </div>
    </form>
    <div class="row">
      ${dryRun === null
        ? html`<button type="button" onClick=${() => prune(true)} disabled=${busy} data-test="prune-check">Prune now…</button>`
        : dryRun.length === 0
          ? html`<span data-test="prune-none">Nothing to prune under these limits.</span>
              <button type="button" onClick=${() => setDryRun(null)}>OK</button>`
          : html`<span>Delete ${dryRun.length} recording${dryRun.length === 1 ? "" : "s"}? This cannot be undone.</span>
              <button class="delete" type="button" onClick=${() => prune(false)} disabled=${busy} data-test="prune-confirm">Delete</button>
              <button type="button" onClick=${() => setDryRun(null)}>Keep them</button>`}
      ${pruned !== null && html`<span class="muted small" role="status">Deleted ${pruned}.</span>`}
    </div>
    ${error && html`<p class="error" role="alert">${error}</p>`}
  </section>`;
}

function Decoders() {
  const list = status.value?.decoders ?? [];
  return html`<section class="panel" aria-label="Decoders">
    <h2>Decoders</h2>
    ${list.length === 0 && html`<p class="muted">No decoders known.</p>`}
    <ul class="rows">
      ${list.map(
        (d) => html`<li key=${d.name} class="row">
          <strong>${d.name}</strong>
          <span class=${"badge " + (d.found ? "sent" : "plain")}>${d.found ? "found" : "not found"}</span>
          ${d.version && html`<span class="mono small">${d.version}</span>`}
          ${d.path && html`<span class="mono small path">${d.path}</span>`}
          ${!d.found && d.why_not && html`<span class="muted small">${d.why_not}</span>`}
        </li>`,
      )}
    </ul>
  </section>`;
}

const SIGN_IN = { token: "the pairing cookie", cloudflare: "Cloudflare Access", off: "none" };

function Access({ settings }) {
  const [pair, setPair] = useState(null);
  const [tls, setTls] = useState(null);
  const [confirming, setConfirming] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  useEffect(() => {
    api("api/tls").then(setTls, () => setTls(null));
  }, []);

  async function show() {
    try {
      setPair((await api("api/pair")).url);
    } catch (failure) {
      setError(words(failure));
    }
  }
  async function rotate() {
    setBusy(true);
    setError(null);
    try {
      await api("api/token/rotate", { method: "POST" });
      setPair(null);
      setConfirming(false);
      if (!gateway) paired.value = false; // this browser's cookie came from the old token
    } catch (failure) {
      setError(words(failure));
    } finally {
      setBusy(false);
    }
  }
  const http = settings.http ?? {};
  const gateway = gatewaySignIn(access.value); // this page is signed in by the gateway: no pairing here
  return html`<section class="panel" aria-label="Access">
    <h2>Access</h2>
    ${gateway
      ? html`<p class="small" data-test="gateway-sign-in">
          ${access.value.auth === "cloudflare" ? "Cloudflare Access signs you in here" : "This address asks for no sign-in of its own (http.auth off)"}:
          no pairing needed. Pairing is for browsers on the bench's own address.
        </p>`
      : html`<div class="row">
          ${pair
            ? html`<button type="button" onClick=${() => setPair(null)}>Hide the pairing link</button>`
            : html`<button type="button" onClick=${show} data-test="pair-show">Show the pairing link</button>`}
        </div>`}
    ${pair &&
    html`<div class="pairing" data-test="pairing">
      <p class="warn-line small">This link carries your token: anyone with it can use the bench.</p>
      <p class="mono small break" data-test="pair-url">${pair}</p>
      <img src="api/pair.svg" alt="The pairing link as a QR code" class="qr" width="200" height="200" />
    </div>`}
    <div class="danger">
      ${confirming
        ? html`<p>
              ${gateway
                ? "This only affects local browsers and scripts: each must pair again. This page stays signed in."
                : "Every paired browser and script must pair again, this one too."}
            </p>
            ${access.value.public &&
            !gateway &&
            html`<p class="small" data-test="rotate-public-note">
              You are on the public URL: to pair again, run <code>m17bench pair</code> on the bench machine.
            </p>`}
            <div class="row">
              <button class="delete" onClick=${rotate} disabled=${busy} data-test="token-rotate-confirm">Rotate the token</button>
              <button onClick=${() => setConfirming(false)} disabled=${busy}>Keep it</button>
            </div>`
        : html`<button class="delete" onClick=${() => setConfirming(true)} data-test="token-rotate">Rotate the token…</button>`}
    </div>
    ${tls?.on &&
    html`<p class="small">
      HTTPS with the bench's own certificate authority:
      <a href="api/tls/ca.crt" download>CA certificate (.crt)</a> · <a href="api/tls/ca.pem" download>.pem</a>
      ${tls.fingerprint && html`<br /><span class="mono break">${tls.fingerprint}</span>`}
    </p>`}
    <p class="small" data-test="settings-public">
      ${http.public_url
        ? html`Public URL <span class="mono break">${http.public_url}</span>: sending from it is
            ${http.public_allow_transmit ? "on" : "off"} (<code>http.public_allow_transmit</code>); sign-in there:
            ${SIGN_IN[http.auth ?? "token"]} (<code>http.auth</code>).`
        : "No public URL (http.public_url) is set."}
    </p>
    <p class="muted small">Listening on <span class="mono">${http.bind}:${http.port}</span>${http.tls ? " (HTTPS)" : ""}; change it in the config file and restart.</p>
    ${error && html`<p class="error" role="alert">${error}</p>`}
  </section>`;
}

export function Settings() {
  const [settings, setSettings] = useState(null);
  const [error, setError] = useState(null);
  useEffect(() => {
    api("api/settings").then(setSettings, (failure) => setError(words(failure)));
  }, []);
  if (error) return html`<p class="error">Could not read the settings: ${error}</p>`;
  if (!settings) return html`<p class="muted">Reading the settings…</p>`;
  return html`<div class="settings">
    <${Operator} settings=${settings} onSettings=${setSettings} />
    <${Links} />
    <${Limits} settings=${settings} onSettings=${setSettings} />
    <${Capture} settings=${settings} onSettings=${setSettings} />
    <${Decoders} />
    <${Access} settings=${settings} />
  </div>`;
}
