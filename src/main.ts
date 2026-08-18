import "@fontsource-variable/material-symbols-outlined/full.css";
import "./lib/styles/global.css";
import "./lib/styles/layout.css";
import "./lib/styles/components.css";
import "@xterm/xterm/css/xterm.css";

import { mount } from "svelte";
import App from "./App.svelte";
import { initTaskApi } from "./lib/stores";

const app = mount(App, {
  target: document.getElementById("app")!,
});

initTaskApi();

export default app;
