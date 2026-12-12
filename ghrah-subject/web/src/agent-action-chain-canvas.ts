import type { PropType } from "vue";
import { computed, defineComponent, h, nextTick, onMounted, onUnmounted, ref, useId, watch } from "vue";
import type { ChainNode, ChainTopology } from "./agent-manager-client.ts";
import { chainNodeLabel } from "./agent-manager-client.ts";
import { layoutActionChain, layoutBranchTopology, NODE_HEIGHT, NODE_WIDTH } from "./agent-action-chain-layout.ts";

const legend = [
  { key: "model", label: "模型" }, { key: "tool", label: "工具" },
  { key: "turn", label: "轮次" }, { key: "problem", label: "失败或中断" },
] as const;

function category({ kind, error_code, settlement }: ChainNode) {
  if (settlement === "turn_failed" || settlement === "turn_interrupted") return "problem";
  if (error_code && (kind === "model_replied" || kind === "tool_returned")) return "problem";
  if (kind.startsWith("model_")) return "model";
  if (kind.startsWith("tool_")) return "tool";
  return "turn";
}

export const ActionChainCanvas = defineComponent({
  props: {
    nodes: { type: Array as PropType<readonly ChainNode[]>, required: true },
    topology: Object as PropType<ChainTopology | null>,
    branchNames: Object as PropType<Readonly<Record<string, string>>>,
    selected: { type: String as PropType<string | null>, default: null },
  },
  emits: { select: (_nodeId: string | null) => true },
  setup(props, { emit }) {
    const viewport = ref<HTMLElement | null>(null);
    const graph = computed(() => props.topology ? layoutBranchTopology(props.topology) : layoutActionChain(props.nodes));
    const captionClip = `action-chain-caption-${useId()}`;

    let resize: ResizeObserver | undefined;
    let atEnd = true;
    function trackScroll() {
      const element = viewport.value;
      if (element) atEnd = element.scrollWidth - element.clientWidth - element.scrollLeft < 2;
    }
    onMounted(() => {
      const element = viewport.value;
      if (!element) return;
      element.scrollLeft = element.scrollWidth;
      resize = new ResizeObserver(() => {
        if (atEnd) element.scrollLeft = element.scrollWidth;
      });
      resize.observe(element);
    });
    onUnmounted(() => resize?.disconnect());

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

    const forkIds = computed(() => new Set(props.topology?.forks ?? []));

    function focusFork() {
      const element = viewport.value;
      const fork = graph.value.nodes.filter(({ node }) => forkIds.value.has(node.node_id)).at(-1);
      if (!element || !fork) return;
      element.scrollLeft = Math.max(0, fork.x - element.clientWidth / 3);
      element.scrollTop = Math.max(0, fork.y - element.clientHeight / 3);
      trackScroll();
    }

    function select(event: Event, nodeId: string) {
      event.stopPropagation();
      emit("select", nodeId);
    }

    return () => {
      const layout = graph.value;
      const head = props.nodes[0]?.node_id;
      const lanes = props.topology?.lanes ?? [];
      const heads = new Map<string, string[]>();
      for (const lane of lanes) {
        const names = heads.get(lane.head_node_id) ?? [];
        names.push(props.branchNames?.[lane.branch_id] ?? "分支");
        heads.set(lane.head_node_id, names);
      }
      return h("div", { class: "ac-canvas" }, [
        h("div", { class: "ac-legend", "aria-label": "节点图例" }, [
          ...legend.map(({ key, label }) => h("span", { key, class: ["ac-legend-item", `ac-kind-${key}`] },
            [h("i", { "aria-hidden": "true" }), label])),
          !!forkIds.value.size && h("button", { type: "button", onClick: focusFork }, "定位分叉"),
        ]),
        lanes.length > 0 && h("ul", { class: "ac-lanes", "aria-label": "分支泳道" }, lanes.map((lane, index) =>
          h("li", { key: lane.branch_id }, [h("span", { class: "ac-lane-index" }, String(index + 1)),
            props.branchNames?.[lane.branch_id] ?? "分支",
            lane.truncated && h("span", { class: "ac-muted" }, "更早祖先未核实"),
          ]))),
        h("div", { ref: viewport, class: "ac-canvas-viewport", onScrollPassive: trackScroll, onClick: () => emit("select", null) }, [
          h("svg", {
            width: layout.width, height: layout.height, class: "ac-canvas-svg", role: "group", "aria-label": "ActionChain 画布",
          }, [
            h("defs", [h("clipPath", { id: captionClip }, [h("rect", { x: 20, width: NODE_WIDTH - 33, height: NODE_HEIGHT })])]),
            ...lanes.map((lane, index) => h("line", {
              key: lane.branch_id, x1: 0, x2: layout.width, y1: (index + .5) * 96,
              y2: (index + .5) * 96, class: "ac-lane-rule", "aria-hidden": "true",
            })),
            ...layout.edges.map((edge) => h("path", {
              key: edge.toId, class: ["ac-edge", edge.dashed && "ac-edge--dashed"], d: edge.path,
            }, edge.omitted ? [h("title", `已核实路径，省略 ${edge.omitted} 个节点`)] : undefined)),
            ...layout.nodes.map(({ node, x, y }) => {
              const label = `${chainNodeLabel(node)}${node.tool_name ? ` · ${node.tool_name}` : ""}`;
              const time = node.recorded_at === null ? "" : new Date(node.recorded_at).toLocaleTimeString("zh-CN");
              return h("g", {
                key: node.node_id, class: ["ac-node", `ac-kind-${category(node)}`],
                transform: `translate(${x}, ${y - NODE_HEIGHT / 2})`, tabindex: 0, role: "button",
                "aria-label": label, "aria-description": time, "aria-pressed": props.selected === node.node_id,
                "data-node-id": node.node_id, "data-fork": forkIds.value.has(node.node_id) || undefined,
                onClick: (event: MouseEvent) => select(event, node.node_id),
                onKeydown: (event: KeyboardEvent) => {
                  if (event.key === "Enter" || event.key === " ") {
                    event.preventDefault();
                    select(event, node.node_id);
                  }
                },
              }, [
                h("title", [label, time, heads.get(node.node_id)?.join("、")].filter(Boolean).join(" · ")),
                h("rect", { class: "ac-node-box", width: NODE_WIDTH, height: NODE_HEIGHT, rx: 6 }),
                h("circle", { class: "ac-node-tint", cx: 10, cy: 24, r: 3.5 }),
                h("rect", { class: "ac-node-tint", x: NODE_WIDTH - 6, y: 6, width: 3, height: NODE_HEIGHT - 12, rx: 1.5 }),
                h("text", { class: "ac-node-time", x: 20, y: 20 }, time),
                h("text", { class: "ac-node-caption", x: 20, y: 36, "clip-path": `url(#${captionClip})` }, label),
                forkIds.value.has(node.node_id) && h("text", {
                  class: "ac-fork-label", x: 16, y: -8, "aria-hidden": "true",
                }, "分叉"),
                (node.node_id === head || heads.has(node.node_id)) && h("text", {
                  class: "ac-head-badge", x: NODE_WIDTH - 16, y: 20,
                }, heads.get(node.node_id)?.length && heads.get(node.node_id)!.length > 1 ? "共享分支头" : "分支头"),
              ]);
            }),
          ]),
        ]),
      ]);
    };
  },
});
