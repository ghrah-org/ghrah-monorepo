// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

/**
 * Observer 动态构件入口：导出能力坞图标与自持页面。
 * 嵌入环境只通过 `host.request` 访问同源 `/api/v1/quality` 与选择器目录；
 * 独立部署由引导页提供 `window.__GHRAH_QUALITY_CONFIG__` 或 `?quality-*` 查询参数。
 */

import { h, type VNode } from "vue";

import { QualityView } from "./view.ts";

export { QualityView } from "./view.ts";
export { createWorkbench, type QualityWorkbench, type QualityWorkbenchOptions } from "./workbench.ts";
export { qualityStyles, installQualityStyles } from "./styles.ts";

/** 质检能力坞入口图标：带勾选印章的质检清单，沿用 host currentColor。 */
export function QualityIcon(): VNode {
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
        d: "M7 3.5h10a2 2 0 0 1 2 2v13a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2v-13a2 2 0 0 1 2-2Z",
        stroke: "currentColor",
        "stroke-width": 1.7,
        "stroke-linejoin": "round",
      }),
      h("path", {
        d: "M9 3.5V6h6V3.5",
        stroke: "currentColor",
        "stroke-width": 1.7,
        "stroke-linejoin": "round",
      }),
      h("path", {
        d: "m8.6 12.1 2.2 2.2 4.6-4.8",
        stroke: "currentColor",
        "stroke-width": 1.8,
        "stroke-linecap": "round",
        "stroke-linejoin": "round",
      }),
      h("path", {
        d: "M8.4 17.2h7.2",
        stroke: "currentColor",
        "stroke-width": 1.7,
        "stroke-linecap": "round",
        opacity: 0.6,
      }),
    ],
  );
}

/** 兼容能力坞按 `{ Icon, View }` 或具名导出取用的两种登记方式。 */
export const QualityContribution = {
  Icon: QualityIcon,
  View: QualityView,
} as const;
