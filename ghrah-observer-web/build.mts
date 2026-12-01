import { cpSync } from "node:fs";

for (const asset of ["index.html", "style.css"]) {
  cpSync(new URL(`src/${asset}`, import.meta.url), new URL(`dist/${asset}`, import.meta.url));
}
cpSync(
  new URL("node_modules/vue/dist/vue.esm-browser.prod.js", import.meta.url),
  new URL("dist/vue.js", import.meta.url),
);
