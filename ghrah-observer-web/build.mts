import { cpSync, readFileSync, writeFileSync } from "node:fs";

cpSync(new URL("src/index.html", import.meta.url), new URL("dist/index.html", import.meta.url));
const styles = ["src/style.css", "src/desktop/style.css"];
writeFileSync(new URL("dist/style.css", import.meta.url),
  styles.map(path => readFileSync(new URL(path, import.meta.url), "utf8")).join("\n"));
cpSync(
  new URL("node_modules/vue/dist/vue.esm-browser.prod.js", import.meta.url),
  new URL("dist/vue.js", import.meta.url),
);
