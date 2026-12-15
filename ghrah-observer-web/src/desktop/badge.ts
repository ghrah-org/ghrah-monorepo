import { h } from "vue";
import { icon } from "./art.ts";
import { preferences } from "./protocol.ts";
import type { Entry } from "./entries.ts";

export function badge(item: Entry) {
  const settings = item.key === preferences;
  const hue = [...item.title].reduce((sum, ch) => sum + ch.charCodeAt(0), 0) % 360;
  return h("span", { class: ["obs-badge", { settings }], style: { "--hue": hue }, "aria-hidden": "true" },
    settings ? [icon("sliders")] : [item.title.slice(0, 1).toUpperCase()]);
}
