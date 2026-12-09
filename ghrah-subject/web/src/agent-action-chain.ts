import type { PropType } from "vue";
import { defineComponent, h, onMounted, onUnmounted, ref, shallowRef } from "vue";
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
    onMounted(() => { void page.read(); });
    return () => h("section", { "aria-label": "分支节点", "aria-busy": page.loading.value }, [
      notice(page.error.value),
      page.error.value && h("button", { type: "button", onClick: () => page.read() }, "重试读取节点"),
      page.loading.value && !page.data.value.items.length && h("p", { role: "status" }, "正在读取分支节点…"),
      !page.loading.value && !page.error.value && !page.data.value.items.length && h("p", "此分支暂无节点。"),
      page.data.value.items.length > 0 && h(ActionChainCanvas, {
        nodes: page.data.value.items, selected: selected.value,
        onSelect: (nodeId) => { selected.value = nodeId; },
      }),
      page.data.value.next !== null && h("button", {
        type: "button", disabled: page.loading.value, onClick: () => page.read(true),
      }, "加载更早节点"),
      selected.value && h(ChainNodeDetail, {
        key: selected.value, api: props.api, scope: props.scope, nodeId: selected.value,
      }),
      selected.value && props.editable && h("form", {
        class: "project-agent-session-controls",
        onSubmit: (event: Event) => {
          const node_id = selected.value;
          if (!node_id) return;
          submit(event, (data) => create.run("project-agent-chain-fork", {
            ...props.scope, branch_id: props.branch.branch_id, node_id, name: fieldValue(data, "name"),
          }, (value) => emit("forked", forkedBranch(value, props.scope, node_id)), true));
        },
      }, [
        h("label", ["分支名称", h("input", { name: "name", maxlength: 128, required: true })]),
        h("button", { type: "submit", disabled: create.busy.value }, "从选中节点创建分支"),
      ]),
      notice(create.error.value),
    ]);
  },
});
