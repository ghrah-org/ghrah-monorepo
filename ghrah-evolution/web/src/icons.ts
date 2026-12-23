/** 自进化自有图标：四角星与基础操作符，不依赖宿主图标库。 */
import { h, type VNode } from "vue";

export function EvolutionIcon(props: { size?: number; stroke?: number } = {}): VNode {
  return h("svg", {
    viewBox: "0 0 24 24", width: props.size ?? 20, height: props.size ?? 20, fill: "none",
    stroke: "currentColor", "stroke-width": props.stroke ?? 1.8, "stroke-linecap": "round", "stroke-linejoin": "round", "aria-hidden": "true",
  }, [
    h("path", { d: "M12 3.2c.7 5.2 3.6 8.1 8.8 8.8-5.2.7-8.1 3.6-8.8 8.8-.7-5.2-3.6-8.1-8.8-8.8 5.2-.7 8.1-3.6 8.8-8.8Z" }),
    h("path", { d: "M19 3v3M17.5 4.5h3" }),
  ]);
}

export function ChevronIcon(props: { direction?: "left" | "right" } = {}): VNode {
  return h("svg", { viewBox: "0 0 24 24", width: 18, height: 18, fill: "none", stroke: "currentColor", "stroke-width": 1.8, "stroke-linecap": "round", "stroke-linejoin": "round", "aria-hidden": "true" }, [h("path", { d: props.direction === "left" ? "m14 6-6 6 6 6" : "m10 6 6 6-6 6" })]);
}