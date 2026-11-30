// The page: a hash router over the screens in SCREENS (`#/live` by default; an unknown route shows Live).
import htm from "htm";
import { h, render } from "preact";
import { useEffect, useState } from "preact/hooks";
import { connectEvents } from "./api.js";
import { SCREENS, Shell } from "./views/shell.js";

const html = htm.bind(h);

export function route(hash) {
  const name = hash.startsWith("#/") ? hash.slice(2).split(/[/?]/)[0] : "";
  return SCREENS.find((screen) => screen.id === name) ?? SCREENS[0];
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
  return html`<${Shell} active=${screen.id}><${View} /><//>`;
}

render(html`<${App} />`, document.querySelector("#m17bench"));
connectEvents();
