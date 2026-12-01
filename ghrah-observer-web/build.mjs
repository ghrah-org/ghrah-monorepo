import { cpSync } from "node:fs";

cpSync(new URL("src/", import.meta.url), new URL("dist/", import.meta.url), { recursive: true });
cpSync(
  new URL("node_modules/vue/dist/vue.esm-browser.prod.js", import.meta.url),
  new URL("dist/vue.js", import.meta.url),
);
