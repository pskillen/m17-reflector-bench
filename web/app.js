// The page: a hash router over the screens in SCREENS (`#/live` by default; an unknown route shows Live). What follows
// the screen's id (`#/recording/<id>`) reaches the view as `args`, and what follows a `?` (`#/send?clip=…`) as
// `query` (URLSearchParams).
import htm from "htm";
import { h, render } from "preact";
import { useEffect, useState } from "preact/hooks";
import { connectEvents } from "./api.js";
import { SCREENS, Shell } from "./views/shell.js";

const html = htm.bind(h);

function parts(hash) {
  return hash.startsWith("#/") ? hash.slice(2).split("?")[0].split("/") : [""];
}

export function route(hash) {
  const name = parts(hash)[0];
  return SCREENS.find((screen) => screen.id === name) ?? SCREENS[0];
}

export function routeArgs(hash) {
  const [name, ...rest] = parts(hash);
  if (route(hash).id !== name) return [];
  return rest.filter(Boolean).map((part) => {
    try {
      return decodeURIComponent(part);
    } catch {
      return part;
    }
  });
}

export function routeQuery(hash) {
  const at = hash.indexOf("?");
  return new URLSearchParams(at < 0 ? "" : hash.slice(at + 1));
}

function App() {
  const [hash, setHash] = useState(location.hash);
  useEffect(() => {
    const onHash = () => setHash(location.hash);
    addEventListener("hashchange", onHash);
    return () => removeEventListener("hashchange", onHash);
  }, []);
  const screen = route(hash);
  const View = screen.view;
  const args = routeArgs(hash);
  const query = routeQuery(hash);
  const key = [screen.id, ...args].join("/") + "?" + query;
  return html`<${Shell} active=${screen.parent ?? screen.id}><${View} key=${key} args=${args} query=${query} /><//>`;
}

render(html`<${App} />`, document.querySelector("#m17bench"));
connectEvents();
