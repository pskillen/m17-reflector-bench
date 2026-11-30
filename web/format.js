// Small shared helpers for the views.
import { useEffect, useState } from "preact/hooks";

// Date.now(), re-read every `ms` while the component is shown.
export function useNow(ms = 1000) {
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), ms);
    return () => clearInterval(timer);
  }, [ms]);
  return now;
}

export function clockTime(utc) {
  if (!utc) return "";
  const when = new Date(utc);
  return Number.isNaN(when.getTime()) ? "" : when.toLocaleTimeString([], { hour12: false });
}

export function age(ms) {
  if (ms === null || ms === undefined) return "never";
  const s = Math.max(0, Math.round(ms / 1000));
  if (s < 60) return `${s} s ago`;
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  return `${Math.floor(s / 3600)} h ago`;
}

// Local date and time of an ISO UTC stamp, to the second.
export function dateTime(utc) {
  if (!utc) return "";
  const when = new Date(utc);
  if (Number.isNaN(when.getTime())) return "";
  const day = when.toLocaleDateString([], { year: "numeric", month: "2-digit", day: "2-digit" });
  return `${day} ${when.toLocaleTimeString([], { hour12: false })}`;
}

// [kind, words] badges from a stream's issue counts (`counts` on stream_close and on listed recordings).
export function badges(counts = {}) {
  const out = [];
  if (counts.missing) out.push(["gaps", `${counts.missing} missing`]);
  const repeats = (counts.repeats ?? 0) + (counts.conflicts ?? 0);
  if (repeats) out.push(["repeats", `${repeats} repeats`]);
  if (counts.crc_fail) out.push(["crc", `${counts.crc_fail} CRC`]);
  const late = (counts.late ?? 0) + (counts.late_frames ?? 0);
  if (late) out.push(["late", `${late} late`]);
  return out;
}

// The address of one file of a recording, relative to the page.
export function recordingFile(id, name) {
  return `api/recordings/${encodeURIComponent(id)}/files/${encodeURIComponent(name)}`;
}

export function seconds(value) {
  return typeof value === "number" ? `${value.toFixed(1)} s` : "";
}
