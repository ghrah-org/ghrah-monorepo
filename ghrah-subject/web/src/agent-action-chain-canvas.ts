import type { PropType } from "vue";
import { computed, defineComponent, h, nextTick, onMounted, ref, useId, watch } from "vue";
import type { ChainNode } from "./agent-manager-client.ts";
import { chainNodeLabel } from "./agent-manager-client.ts";
import { layoutActionChain, NODE_HEIGHT, NODE_WIDTH } from "./agent-action-chain-layout.ts";
import { actionChainCanvasStyles } from "./agent-action-chain-styles.ts";

const legend = [
  { key: "model", label: "模型" }, { key: "tool", label: "工具" },
  { key: "turn", label: "轮次" }, { key: "problem", label: "失败或中断" },
] as const;

function category({ kind, error_code }: ChainNode) {
  if (error_code && (kind === "model_replied" || kind === "tool_returned")) return "problem";
  if (kind.startsWith("model_")) return "model";
  if (kind.startsWith("tool_")) return "tool";
  if (kind === "turn_failed" || kind === "turn_interrupted") return "problem";
  return "turn";
}

export const ActionChainCanvas = defineComponent({
  props: {
    nodes: { type: Array as PropType<readonly ChainNode[]>, required: true },
    selected: { type: String as PropType<string | null>, default: null },
  },
  emits: { select: (_nodeId: string | null) => true },
  setup(props, { emit }) {
    const viewport = ref<HTMLElement | null>(null);
    const graph = computed(() => layoutActionChain(props.nodes));
    const captionClip = `action-chain-caption-${useId()}`;

    onMounted(() => {
      if (viewport.value) viewport.value.scrollLeft = viewport.value.scrollWidth;
    });

    watch(graph, async (current, previous) => {
      const element = viewport.value;
      if (!element) return;
      const { scrollLeft, scrollTop, clientWidth } = element;
      const anchor = previous.nodes.find(({ x }) => x + NODE_WIDTH > scrollLeft && x < scrollLeft + clientWidth);
      const moved = anchor && current.nodes.find(({ node }) => node.node_id === anchor.node.node_id);
      await nextTick();
      if (viewport.value === element) {
        element.scrollLeft = anchor && moved ? scrollLeft + moved.x - anchor.x : scrollLeft;
        element.scrollTop = anchor && moved ? scrollTop + moved.y - anchor.y : scrollTop;
      }
    });

    function select(event: Event, nodeId: string) {
      event.stopPropagation();
      emit("select", nodeId);
    }

    return () => {
      const layout = graph.value;
      const head = props.nodes[0]?.node_id;
      return h("div", { class: "ac-canvas" }, [
        h("style", actionChainCanvasStyles),
        h("div", { class: "ac-legend", "aria-label": "节点图例" }, legend.map(({ key, label }) => h("span", {
          key, class: ["ac-legend-item", `ac-kind-${key}`],
        }, [h("i", { "aria-hidden": "true" }), label]))),
        h("div", { ref: viewport, class: "ac-canvas-viewport", onClick: () => emit("select", null) }, [
          h("svg", {
            width: layout.width, height: layout.height, class: "ac-canvas-svg", role: "group", "aria-label": "ActionChain 画布",
          }, [
            h("defs", [h("clipPath", { id: captionClip }, [h("rect", { x: 20, width: NODE_WIDTH - 33, height: NODE_HEIGHT })])]),
            ...layout.edges.map((edge) => h("path", {
              key: edge.toId, class: ["ac-edge", edge.dashed && "ac-edge--dashed"], d: edge.path, "aria-hidden": "true",
            })),
            ...layout.nodes.map(({ node, x, y }) => {
              const label = `${chainNodeLabel(node)}${node.tool_name ? ` · ${node.tool_name}` : ""}`;
              const time = node.recorded_at === null ? "" : new Date(node.recorded_at).toLocaleTimeString("zh-CN");
              return h("g", {
                key: node.node_id, class: ["ac-node", `ac-kind-${category(node)}`],
                transform: `translate(${x}, ${y - NODE_HEIGHT / 2})`, tabindex: 0, role: "button",
                "aria-label": label, "aria-description": time, "aria-pressed": props.selected === node.node_id,
                onClick: (event: MouseEvent) => select(event, node.node_id),
                onKeydown: (event: KeyboardEvent) => {
                  if (event.key === "Enter" || event.key === " ") {
                    event.preventDefault();
                    select(event, node.node_id);
                  }
                },
              }, [
                h("title", `${label} · ${time}`),
                h("rect", { class: "ac-node-box", width: NODE_WIDTH, height: NODE_HEIGHT, rx: 6 }),
                h("circle", { class: "ac-node-tint", cx: 10, cy: 24, r: 3.5 }),
                h("rect", { class: "ac-node-tint", x: NODE_WIDTH - 6, y: 6, width: 3, height: NODE_HEIGHT - 12, rx: 1.5 }),
                h("text", { class: "ac-node-time", x: 20, y: 20 }, time),
                h("text", { class: "ac-node-caption", x: 20, y: 36, "clip-path": `url(#${captionClip})` }, label),
                node.node_id === head && h("text", { class: "ac-head-badge", x: NODE_WIDTH - 16, y: 20 }, "分支头"),
              ]);
            }),
          ]),
        ]),
      ]);
    };
  },
});
