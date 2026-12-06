import type { PropType } from "vue";
import { defineComponent, h, onMounted, onUnmounted, ref, shallowRef } from "vue";
import type { ChainBranch, ChainNode, SessionScope } from "./agent-manager-client.ts";
import { agentManagerApi, nodeLabels } from "./agent-manager-client.ts";
import type { ManagementApi } from "./api.ts";
import { notice, usePage } from "./controls.ts";

const scopeProps = {
  api: { type: Object as PropType<ManagementApi>, required: true },
  scope: { type: Object as PropType<SessionScope>, required: true },
} as const;

const ChainNodeDetail = defineComponent({
  props: { ...scopeProps, branchId: { type: String, required: true }, nodeId: { type: String, required: true } },
  setup(props) {
    const result = shallowRef<ChainNode | null>(null);
    const error = ref("");
    const lifetime = new AbortController();
    const api = agentManagerApi(props.api);
    async function read() {
      error.value = "";
      try {
        const node = await api.node(props.scope, props.branchId, props.nodeId, lifetime.signal);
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

const BranchHistory = defineComponent({
  props: {
    ...scopeProps,
    branch: { type: Object as PropType<ChainBranch>, required: true },
  },
  setup(props) {
    const api = agentManagerApi(props.api);
    const page = usePage((before, signal) => api.history(props.scope, props.branch.branch_id, before, signal));
    const selected = ref<string | null>(null);
    onMounted(() => { void page.read(); });
    return () => h("section", { "aria-label": "分支节点", "aria-busy": page.loading.value }, [
      notice(page.error.value),
      page.error.value && h("button", { type: "button", onClick: () => page.read() }, "重试读取节点"),
      !page.loading.value && !page.error.value && !page.data.value.items.length && h("p", "此分支暂无节点。"),
      h("ol", { class: "agent-chain-nodes" }, page.data.value.items.map((node) => h("li", { key: node.node_id }, [
        h("button", {
          type: "button", "aria-pressed": node.node_id === selected.value,
          onClick: () => { selected.value = node.node_id; },
        }, `${nodeLabels[node.kind] ?? node.kind}${node.tool_name ? ` · ${node.tool_name}` : ""}`),
        h("time", { datetime: node.recorded_at }, new Date(node.recorded_at).toLocaleString("zh-CN")),
        node.node_id === page.data.value.items[0]?.node_id && h("span", "分支头"),
      ]))),
      page.data.value.next !== null && h("button", {
        type: "button", disabled: page.loading.value, onClick: () => page.read(true),
      }, "加载更早节点"),
      selected.value && h(ChainNodeDetail, {
        key: selected.value, api: props.api, scope: props.scope, branchId: props.branch.branch_id, nodeId: selected.value,
      }),
    ]);
  },
});

export const AgentActionChain = defineComponent({
  props: scopeProps,
  setup(props) {
    const api = agentManagerApi(props.api);
    const branches = shallowRef<ChainBranch[] | null>(null);
    const branchId = ref("");
    const error = ref("");
    const reading = ref(false);
    const expanded = ref(false);
    const version = ref(0);
    const lifetime = new AbortController();
    onUnmounted(() => lifetime.abort());

    async function read() {
      if (reading.value) return;
      reading.value = true;
      error.value = "";
      try {
        const loaded = await api.branches(props.scope, lifetime.signal);
        if (lifetime.signal.aborted) return;
        branches.value = loaded;
        if (!loaded.some((item) => item.branch_id === branchId.value)) branchId.value = loaded[0]?.branch_id ?? "";
        version.value += 1;
      } catch {
        if (!lifetime.signal.aborted) error.value = "无法读取 ActionChain 分支。";
      } finally {
        reading.value = false;
      }
    }

    return () => {
      const branch = branches.value?.find((item) => item.branch_id === branchId.value);
      return h("details", {
        class: "agent-chain", onToggle: (event: Event) => {
          if (!(event.currentTarget instanceof HTMLDetailsElement)) return;
          expanded.value = event.currentTarget.open;
          if (expanded.value && branches.value === null) void read();
        },
      }, [
        h("summary", "ActionChain"),
        expanded.value && h("section", { "aria-label": "ActionChain", "aria-busy": reading.value }, [
          h("div", { class: "project-agent-session-controls" }, [
            branches.value && branches.value.length > 0 && h("label", ["分支", h("select", {
              value: branchId.value,
              onChange: (event: Event) => { branchId.value = (event.currentTarget as HTMLSelectElement).value; },
            }, branches.value.map((item) => h("option", { value: item.branch_id, key: item.branch_id }, item.name)))]),
            h("button", { type: "button", disabled: reading.value, onClick: read }, "刷新 ActionChain"),
          ]),
          notice(error.value),
          branches.value?.length === 0 && h("p", "此会话尚无已记录的执行链。"),
          branch && h(BranchHistory, { key: `${branch.branch_id}:${version.value}`, api: props.api, scope: props.scope, branch }),
        ]),
      ]);
    };
  },
});
