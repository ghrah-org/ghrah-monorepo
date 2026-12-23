import { h, type VNode } from "vue";

const PATHS: Readonly<Record<string, readonly string[]>> = {
  shield: ["M12 3 4.8 6v5.4c0 4.4 2.9 7.6 7.2 9.6 4.3-2 7.2-5.2 7.2-9.6V6L12 3Z"],
  check: ["m5 12.5 4.3 4.3L19 7.2"],
  cross: ["m7 7 10 10M17 7 7 17"],
  minus: ["M6 12h12"],
  plus: ["M12 5v14M5 12h14"],
  back: ["M19 12H5m6-6-6 6 6 6"],
  chevron: ["m9 5 7 7-7 7"],
  refresh: ["M20 7v5h-5", "M4.8 9.2A8 8 0 0 1 19 7l1 5", "M4 17v-5h5", "M19.2 14.8A8 8 0 0 1 5 17l-1-5"],
  info: ["M12 11v6", "M12 7.4v.2", "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18Z"],
  alert: ["M12 8v5", "M12 16.4v.2", "M10.3 3.9 2.6 17.3A2 2 0 0 0 4.3 20h15.4a2 2 0 0 0 1.7-2.7L13.7 3.9a2 2 0 0 0-3.4 0Z"],
  file: ["M14 3H6.5A1.5 1.5 0 0 0 5 4.5v15A1.5 1.5 0 0 0 6.5 21h11a1.5 1.5 0 0 0 1.5-1.5V8l-5-5Z", "M14 3v5h5"],
  clock: ["M12 7v5l3.2 2", "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18Z"],
  spark: ["m12 3 1.8 5.2L19 10l-5.2 1.8L12 17l-1.8-5.2L5 10l5.2-1.8L12 3Z"],
  lock: ["M7 10V7a5 5 0 0 1 10 0v3", "M6 10h12a1 1 0 0 1 1 1v8a1 1 0 0 1-1 1H6a1 1 0 0 1-1-1v-8a1 1 0 0 1 1-1Z"],
  eye: ["M2.5 12s3.5-6 9.5-6 9.5 6 9.5 6-3.5 6-9.5 6-9.5-6-9.5-6Z", "M12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6Z"],
  bulb: ["M9 18h6", "M10 21h4", "M8.4 14.7a6 6 0 1 1 7.2 0c-.7.5-1.1 1.3-1.1 2.1H9.5c0-.8-.4-1.6-1.1-2.1Z"],
};
const FILLED = new Set(["shield"]);

/** 模块自有的内联图标，避免从宿主或其他构件引入组件。 */
export function icon(name: keyof typeof PATHS | string, extra: Readonly<Record<string, unknown>> = {}): VNode {
  const filled = name === "shield";
  return h("svg", {
    viewBox: "0 0 24 24",
    fill: filled ? "currentColor" : "none",
    stroke: filled ? "none" : "currentColor",
    "stroke-width": 1.65,
    "stroke-linecap": "round",
    "stroke-linejoin": "round",
    "aria-hidden": "true",
    focusable: "false",
    ...extra,
  }, (PATHS[name] ?? PATHS.info ?? []).map((d) => h("path", { d })));
}

/** 质检图标同时用于能力坞入口与页面品牌，不依赖外部资源。 */
export function QualityIcon(): VNode {
  return h("svg", {
    viewBox: "0 0 24 24",
    fill: "none",
    "aria-hidden": "true",
    focusable: "false",
  }, [
    h("path", {
      d: "M12 2.75 4.5 5.9v5.5c0 4.55 2.95 8.15 7.5 10.1 4.55-1.95 7.5-5.55 7.5-10.1V5.9L12 2.75Z",
      fill: "currentColor",
      opacity: 0.18,
    }),
    h("path", {
      d: "M12 2.75 4.5 5.9v5.5c0 4.55 2.95 8.15 7.5 10.1 4.55-1.95 7.5-5.55 7.5-10.1V5.9L12 2.75Z",
      stroke: "currentColor",
      "stroke-width": 1.55,
      "stroke-linejoin": "round",
    }),
    h("path", {
      d: "m8.2 11.95 2.55 2.55 5-5.15",
      stroke: "currentColor",
      "stroke-width": 1.8,
      "stroke-linecap": "round",
      "stroke-linejoin": "round",
    }),
  ]);
}
