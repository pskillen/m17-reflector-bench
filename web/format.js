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

export function seconds(value) {
  return typeof value === "number" ? `${value.toFixed(1)} s` : "";
}
