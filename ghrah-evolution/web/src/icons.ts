// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

import { h, type VNode } from "vue";

/** 自进化能力坞入口图标：环路中向上生长的新芽，不依赖外部资源。 */
export function EvolutionIcon(): VNode {
  return h(
    "svg",
    {
      viewBox: "0 0 24 24",
      fill: "none",
      "aria-hidden": "true",
      focusable: "false",
    },
    [
      h("path", {
        d: "M19.2 9.6A8 8 0 1 0 19.5 15",
        stroke: "currentColor",
        "stroke-width": 1.7,
        "stroke-linecap": "round",
      }),
      h("path", {
        d: "M19.6 4.6v5h-5",
        stroke: "currentColor",
        "stroke-width": 1.7,
        "stroke-linecap": "round",
        "stroke-linejoin": "round",
      }),
      h("path", {
        d: "M12 16.8v-6.2",
        stroke: "currentColor",
        "stroke-width": 1.7,
        "stroke-linecap": "round",
      }),
      h("path", {
        d: "M12 12.4c0-2.3 1.5-3.9 4-3.9 0 2.5-1.6 3.9-4 3.9Z",
        fill: "currentColor",
        opacity: 0.85,
      }),
      h("path", {
        d: "M12 14.6c0-1.8-1.2-3.1-3.4-3.1 0 1.9 1.3 3.1 3.4 3.1Z",
        fill: "currentColor",
        opacity: 0.55,
      }),
    ],
  );
}
