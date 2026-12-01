// Talking to the bench. Every URL is relative to the page, so the bench also works under a path behind a proxy.
import { access, applyEvent, applyStatus, connected, paired } from "./state.js";

export class ApiError extends Error {
  constructor(status, error, refusal = null) {
    super(error);
    this.status = status;
    this.error = error;
    this.refusal = refusal;
  }
}

// `path` is relative (`api/status`). JSON in and out; throws ApiError. A 401 means this browser is not paired, or (when
// the answer says `auth: "cloudflare"`) that its Cloudflare Access sign-in is no longer good.
export async function api(path, { method = "GET", body } = {}) {
  const headers = { Accept: "application/json" };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  let response;
  try {
    response = await fetch(path, {
      method,
      headers,
      credentials: "same-origin",
      cache: "no-store",
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    throw new ApiError(0, "the bench did not answer");
  }
  let data = null;
  const text = await response.text();
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      data = null;
    }
  }
  if (response.status === 401) {
    if (data?.auth === "cloudflare") access.value = { ...access.peek(), public: true, auth: "cloudflare" };
    paired.value = false;
  }
  if (!response.ok) {
    throw new ApiError(response.status, data?.error ?? `HTTP ${response.status}`, data?.refusal ?? null);
  }
  return data;
}

async function refreshStatus() {
  try {
    applyStatus(await api("api/status"));
  } catch {
    // Not paired (api() noted it) or the bench is away: the socket's retry tries again.
  }
}

// The read-only live socket: `hello` (a whole status), then daemon events and keep-alives. Reconnects with backoff
// from 0.25 s to 8 s. `onEvent` (optional) also sees every message.
export function connectEvents(onEvent = () => {}) {
  let delay = 250;

  function open() {
    connected.value = "connecting";
    const url = new URL("api/ws", location.href);
    url.protocol = location.protocol === "https:" ? "wss:" : "ws:";
    url.hash = "";
    const socket = new WebSocket(url);

    socket.addEventListener("message", ({ data }) => {
      let message;
      try {
        message = JSON.parse(data);
      } catch {
        return;
      }
      if (message.type === "hello") {
        delay = 250;
        connected.value = "open";
        applyStatus(message.status);
      } else if (message.type === "keepalive") {
        refreshStatus(); // keeps link ages and arming time honest between events
      } else if (!applyEvent(message)) {
        refreshStatus(); // something new, such as a link added elsewhere
      }
      onEvent(message);
    });

    socket.addEventListener("close", async () => {
      connected.value = "closed";
      const retryAt = performance.now() + delay;
      delay = Math.min(delay * 2, 8000);
      // A refused handshake looks like any other close: the status read says whether pairing is the reason.
      await refreshStatus();
      setTimeout(open, Math.max(0, retryAt - performance.now()));
    });
  }

  open();
}
