// The frame round every screen: header, the TX band and armed strip, the screen list (side rail, or a bottom bar on a
// phone), and the not-paired panel. Later screens add themselves to SCREENS.
import htm from "htm";
import { h } from "preact";
import { useState } from "preact/hooks";
import { api } from "../api.js";
import { useNow } from "../format.js";
import { access, armedUntil, connected, gatewaySignIn, notice, paired, status, tx, txSeen } from "../state.js";
import { Compare } from "./compare.js";
import { Echo } from "./echo.js";
import { Library } from "./library.js";
import { Live } from "./live.js";
import { Recording } from "./recording.js";
import { Send } from "./send.js";
import { Settings } from "./settings.js";

const html = htm.bind(h);

// {id, label, view, hidden?, parent?}: `#/<id>` shows `view`. The first is the default. A `hidden` screen is left out
// of the screen list; while it shows, its `parent` is marked as the current one.
export const SCREENS = [
  { id: "live", label: "Live", view: Live },
  { id: "library", label: "Library", view: Library },
  { id: "send", label: "Send", view: Send },
  { id: "echo", label: "Echo", view: Echo },
  { id: "settings", label: "Settings", view: Settings },
  { id: "recording", label: "Recording", view: Recording, hidden: true, parent: "library" },
  { id: "compare", label: "Compare", view: Compare, hidden: true, parent: "library" },
];

const ON_AIR = new Set(["transmitting", "waiting_for_module"]);

export async function act(path, words) {
  try {
    return await api(path, { method: "POST" });
  } catch (error) {
    notice.value = { words: `${words}: ${error.error ?? error.message}`, at: Date.now() };
    return null;
  }
}

function TxBand() {
  const state = tx.value;
  const now = useNow(500);
  const [stopping, setStopping] = useState(false);
  if (!state || !ON_AIR.has(state.state)) return null;
  const current = state.current ?? {};
  const seen = txSeen.value;
  const elapsed = seen ? Math.max(0, (now - seen.at) / 1000) : 0;
  const waiting = state.state === "waiting_for_module";
  async function stop() {
    setStopping(true);
    await act("api/tx/stop", "Could not stop");
    setStopping(false);
  }
  return html`<div class="tx-band" data-test="tx-band" role="alert">
    <span class="tx-what">
      <strong>${waiting ? "Waiting for the module" : "On air"}</strong>
      <span>${current.callsign ?? state.callsign ?? ""}</span>
      <span>→ ${current.link_id ?? "?"} ${current.module ?? ""}</span>
      <span class="tx-elapsed">${elapsed.toFixed(0)} s</span>
    </span>
    <button class="tx-stop" data-test="tx-stop" onClick=${stop} disabled=${stopping}>Stop</button>
  </div>`;
}

function ArmedStrip() {
  const state = tx.value;
  const now = useNow(1000);
  if (!state?.armed || ON_AIR.has(state.state)) return null;
  const left = Math.max(0, Math.ceil(((armedUntil.value ?? now) - now) / 60000));
  return html`<div class="armed-strip" data-test="armed-strip" role="status">
    <span><strong>Armed</strong> for sending: ${left} min left</span>
    <button onClick=${() => act("api/tx/disarm", "Could not disarm")}>Disarm</button>
  </div>`;
}

function Header() {
  const state = connected.value;
  const words = { connecting: "Connecting…", open: "Live", closed: "Connection lost" }[state];
  return html`<header class="top">
    <a class="name" href="#/live">M17 bench</a>
    <span class="connection" role="status" data-test="connection">
      <span class=${"dot " + state}></span>${words}
    </span>
    <span class="operator">${status.value?.operator_callsign ?? ""}</span>
  </header>`;
}

function Screens({ active }) {
  return html`<nav class="screens" aria-label="Screens">
    ${SCREENS.filter((screen) => !screen.hidden).map(
      ({ id, label }) =>
        html`<a key=${id} href=${"#/" + id} aria-current=${id === active ? "page" : undefined}>${label}</a>`,
    )}
  </nav>`;
}

function NotPaired() {
  if (gatewaySignIn(access.value)) {
    return html`<section class="panel not-paired" data-test="signed-out">
      <h2>Signed out</h2>
      <p>Cloudflare Access did not vouch for this request: reload the page to sign in again.</p>
    </section>`;
  }
  return html`<section class="panel not-paired" data-test="not-paired">
    <h2>Not paired</h2>
    <p>Open the pairing link from <code>m17bench pair</code> in this browser.</p>
  </section>`;
}

function Notice() {
  const shown = notice.value;
  if (!shown) return null;
  return html`<div class="notice" role="alert">
    <span>${shown.words}</span>
    <button onClick=${() => (notice.value = null)} aria-label="Dismiss">×</button>
  </div>`;
}

export function Shell({ active, children }) {
  return html`<div class="shell">
    <div class="sticky">
      <${TxBand} />
      <${ArmedStrip} />
      <${Header} />
    </div>
    <div class="body">
      <${Screens} active=${active} />
      <main>
        <${Notice} />
        ${paired.value ? children : html`<${NotPaired} />`}
      </main>
    </div>
  </div>`;
}
