import { detailCss } from "./styles/detail.ts";
import { pageCss } from "./styles/page.ts";
import { workbenchCss } from "./styles/workbench.ts";

/**
 * 进化工作台样式按原始三份来源顺序组合：
 * 1. public/evolution-workbench.css（私有深色皮肤与旧工作台组件）
 * 2. evolution.vue scoped style（embedded 宿主 token 覆盖、容器查询）
 * 3. EvolutionTaskView.vue scoped style（收敛到 .evolution-page 下）
 */
export const evolutionStyles = `${workbenchCss}\n${pageCss}\n${detailCss}`;

let installed = false;

/** 幂等注入样式；不依赖 DOM 实现以便单测导入模块。 */
export function installEvolutionStyles(): void {
  if (installed || typeof document === "undefined") return;
  installed = true;
  if (document.querySelector("style[data-ghrah-evolution]")) return;
  const style = document.createElement("style");
  style.dataset.ghrahEvolution = "";
  style.textContent = evolutionStyles;
  document.head.appendChild(style);
}
