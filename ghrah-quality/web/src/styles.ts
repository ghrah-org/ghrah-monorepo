// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

/** 质检工作台样式：作用域基座 + 从原四份 Vue 文件 scoped CSS 迁移的四段样式。 */
import { baseCss } from "./styles/base.ts";
import { dialogCss } from "./styles/dialog.ts";
import { panelCss } from "./styles/panel.ts";
import { reportCss } from "./styles/report.ts";
import { stepperCss } from "./styles/stepper.ts";

export const qualityStyles = `${baseCss}\n${panelCss}\n${stepperCss}\n${reportCss}\n${dialogCss}`;

let installed = false;

/** 幂等注入样式；单测导入模块或 SSR 时不会触碰 DOM。 */
export function installQualityStyles(): void {
  if (installed || typeof document === "undefined") return;
  installed = true;
  if (document.querySelector("style[data-ghrah-quality]")) return;
  const style = document.createElement("style");
  style.dataset.ghrahQuality = "";
  style.textContent = qualityStyles;
  document.head.appendChild(style);
}
