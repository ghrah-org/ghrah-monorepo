import { h, ref } from "/shell/vue.js";

export function EvolutionGlyph() {
  return h("svg", { viewBox: "0 0 24 24", fill: "none", stroke: "currentColor", "stroke-width": "1.8", "stroke-linecap": "round" }, [
    h("path", { d: "M12 3v4m0 10v4M3 12h4m10 0h4M5.6 5.6l2.8 2.8m7.2 7.2 2.8 2.8m0-12.8-2.8 2.8m-7.2 7.2-2.8 2.8" }),
  ]);
}

export function QualityGlyph() {
  return h("svg", { viewBox: "0 0 24 24", fill: "none", stroke: "currentColor", "stroke-width": "1.8", "stroke-linecap": "round", "stroke-linejoin": "round" }, [
    h("path", { d: "M12 3 4.5 6v5.5c0 4.6 3 7.7 7.5 9.5 4.5-1.8 7.5-4.9 7.5-9.5V6L12 3Z" }),
    h("path", { d: "m8.5 12 2.3 2.3 4.7-5" }),
  ]);
}

function panel(kind, title) {
  return {
    setup() {
      const count = ref(0);
      return () => h("section", { class: "dock-fixture-view", "data-dock-view": kind }, [
        h("h1", title),
        h("p", "独立模块渲染的页面，不属于 Subject。"),
        h("button", { type: "button", onClick: () => { count.value += 1; } }, `点击 ${count.value}`),
      ]);
    },
  };
}

export const EvolutionPanel = panel("evolution", "自进化工作台");
export const QualityPanel = panel("quality", "质检工作台");
