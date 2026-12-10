import type { PropType } from "vue";
import { computed, defineComponent, h, onMounted, onUnmounted, ref, shallowRef, watch } from "vue";
import { ActionChainCanvas } from "./agent-action-chain-canvas.ts";
import type { ChainBranch, ChainNode, SessionScope } from "./agent-manager-client.ts";
import { agentManagerApi, forkedBranch, nodeLabels } from "./agent-manager-client.ts";
import type { ManagementApi } from "./api.ts";
import { fieldValue, notice, submit, useCommands, usePage } from "./controls.ts";

const scopeProps = {
  api: { type: Object as PropType<ManagementApi>, required: true },
  scope: { type: Object as PropType<SessionScope>, required: true },
} as const;

const ChainNodeDetail = defineComponent({
  props: { ...scopeProps, nodeId: { type: String, required: true } },
  setup(props) {
    const result = shallowRef<ChainNode | null>(null);
    const error = ref("");
    const lifetime = new AbortController();
    const api = agentManagerApi(props.api);
    async function read() {
      error.value = "";
      try {
        const node = await api.node(props.scope, props.nodeId, lifetime.signal);
        if (!lifetime.signal.aborted) result.value = node;
      } catch {
        if (!lifetime.signal.aborted) error.value = "无法读取节点详情。";
      }
    }
    onMounted(read);
    onUnmounted(() => lifetime.abort());
    return () => {
      const node = result.value;
      const fields: [string, string | null][] = node ? [
        ["节点", node.node_id], ["父节点", node.parent_node_id], ["轮次", node.turn_id],
        ["运行实例", node.instance_id], ["调用编号", node.call_id], ["工具", node.tool_name],
        ["错误码", node.error_code], ["记录时间", node.recorded_at],
      ] : [];
      return h("section", { "aria-label": "节点详情", class: "agent-chain-detail" }, [
        h("h5", node ? nodeLabels[node.kind] ?? node.kind : "节点详情"),
        notice(error.value),
        error.value && h("button", { type: "button", onClick: read }, "重试读取节点"),
        !node && !error.value && h("p", "正在读取节点详情…"),
        node && h("dl", fields.flatMap(([label, value]) => value === null ? [] : [
          h("dt", { key: `${label}-label` }, label), h("dd", { key: `${label}-value` }, value),
        ])),
      ]);
    };
  },
});

export const BranchHistory = defineComponent({
  props: {
    ...scopeProps,
    branch: { type: Object as PropType<ChainBranch>, required: true },
    editable: Boolean,
  },
  emits: { forked: (_branch: ChainBranch) => true },
  setup(props, { emit }) {
    const api = agentManagerApi(props.api);
    const create = useCommands(props.api, async () => {});
    const page = usePage((before, signal) => api.history(props.scope, props.branch.branch_id, before, signal));
    const selected = ref<string | null>(null);
    const groups = computed(() => {
      const result = new Map<string, ChainNode[]>();
      for (const row of new Map(page.data.value.items.map((node) => [node.node_id, node])).values()) {
        const key = row.turn_id ?? row.node_id;
        const members = result.get(key) ?? [];
        members.push(row);
        result.set(key, members);
      }
      return result;
    });
    const allNodes = computed(() => [...new Map(
      page.data.value.items.map((node) => [node.node_id, node]),
    ).values()]);
    const selectedNode = computed(() => allNodes.value.find((node) => node.node_id === selected.value));
    const selectedTurn = computed(() => selectedNode.value?.turn_id ?? selectedNode.value?.node_id);
    const terminal = new Set(["turn_completed", "turn_failed", "turn_interrupted"]);
    const endpoint = computed(() => {
      const turnId = selectedNode.value?.turn_id;
      return turnId ? groups.value.get(turnId)?.find((node) => terminal.has(node.kind)) : undefined;
    });
    function select(nodeId: string | null) {
      selected.value = nodeId;
    }
    async function refresh() {
      const prior = page.data.value;
      const head = props.branch.head_node_id;
      await page.read();
      if (head !== props.branch.head_node_id || page.error.value || !prior.items.length) return;
      const refreshed = page.data.value;
      const joined = new Set(refreshed.items.map((node) => node.node_id));
      if (prior.items.some((node) => joined.has(node.node_id))) {
        page.data.value = {
          ...refreshed, next: prior.next,
          items: [...refreshed.items, ...prior.items.filter((node) => !joined.has(node.node_id))],
        };
      }
    }
    onMounted(() => { void page.read(); });
    watch(() => props.branch.head_node_id, refresh);
    return () => h("section", { "aria-label": "分支节点", "aria-busy": page.loading.value }, [
      notice(page.error.value),
      page.error.value && h("button", { type: "button", onClick: refresh }, "重试读取节点"),
      page.loading.value && !page.data.value.items.length && h("p", { role: "status" }, "正在读取分支节点…"),
      !page.loading.value && !page.error.value && !page.data.value.items.length && h("p", "此分支暂无节点。"),
      allNodes.value.length > 0 && h(ActionChainCanvas, {
        nodes: allNodes.value, selected: selected.value, onSelect: select,
      }),
      groups.value.size > 0 && h("ol", { class: "project-agent-session-history", "aria-label": "分支轮次" },
        [...groups.value.entries()].map(([id, members]) => {
          const end = members.find((node) => terminal.has(node.kind));
          const first = members.find((node) => node.kind === "turn_started");
          const chosen = end ?? members[0];
          if (!chosen) return null;
          const at = new Date(chosen.recorded_at);
          return h("li", { key: id }, h("button", {
            type: "button", "aria-pressed": selectedTurn.value === id, onClick: () => select(chosen.node_id),
          }, [
            nodeLabels[chosen.kind] ?? chosen.kind,
            first && end ? "" : chosen.turn_id ? " · 历史片段" : "",
            Number.isNaN(at.getTime()) ? "" : " · " + at.toLocaleString("zh-CN"),
          ]));
        })),
      page.data.value.next !== null && h("button", {
        type: "button", disabled: page.loading.value, onClick: () => page.read(true),
      }, "加载更早节点"),
      selectedNode.value && h(ChainNodeDetail, {
        key: selectedNode.value.node_id, api: props.api, scope: props.scope, nodeId: selectedNode.value.node_id,
      }),
      endpoint.value && props.editable && h("form", {
        key: endpoint.value.node_id,
        class: "project-agent-session-controls",
        onSubmit: (event: Event) => {
          const node_id = endpoint.value?.node_id;
          if (!node_id) return;
          submit(event, (data) => create.run("project-agent-chain-fork", {
            ...props.scope, branch_id: props.branch.branch_id, node_id, terminal_only: true,
            name: fieldValue(data, "name"),
          }, (value) => emit("forked", forkedBranch(value, props.scope, node_id)), true));
        },
      }, [
        h("label", ["分支名称", h("input", { name: "name", maxlength: 128, required: true })]),
        h("button", { type: "submit", disabled: create.busy.value }, "从轮次结尾派生"),
      ]),
      notice(create.error.value),
    ]);
  },
});
