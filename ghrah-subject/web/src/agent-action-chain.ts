import type { PropType } from "vue";
import { computed, defineComponent, h, onMounted, onUnmounted, ref, shallowRef, watch } from "vue";
import { ActionChainCanvas } from "./agent-action-chain-canvas.ts";
import type { BranchRoomScope, BranchUsage, ChainBranch, ChainNode } from "./agent-manager-client.ts";
import { agentManagerApi, chainNodeLabel, forkedBranch } from "./agent-manager-client.ts";
import { renderUsage } from "./agent-branch-compaction.ts";
import type { ManagementApi } from "./api.ts";
import { fieldValue, notice, submit, useCommands, usePage } from "./controls.ts";

const scopeProps = {
  api: { type: Object as PropType<ManagementApi>, required: true },
  scope: { type: Object as PropType<BranchRoomScope>, required: true },
} as const;

const modelFailures: Readonly<Record<string, string>> = {
  MODEL_INCOMPLETE: "模型响应在完成前结束。这次响应中的工具调用未执行。",
  INVALID_MODEL_OUTPUT: "收到了模型响应，但文字或工具调用未通过解析。这次响应中的工具调用未执行。",
  MODEL_TIMEOUT: "等待模型响应超时。",
  MODEL_UNAVAILABLE: "无法取得可用的模型响应。",
  REPLY_TOO_LARGE: "模型响应超过可接收的大小。",
};

function nodeOutcome(node: ChainNode): string {
  if (node.error_code && Object.hasOwn(modelFailures, node.error_code)) {
    return modelFailures[node.error_code]!;
  }
  switch (node.kind) {
    case "model_replied":
      if (node.error_code) return "这一模型步骤失败，轮次未采用这次响应。";
      return node.model_text === "" ? "模型已返回，可见文字为空。" : "";
    case "tool_requested":
      return `已请求调用 ${node.tool_name ?? "工具"}。`;
    case "tool_returned":
      return `${node.tool_name ?? "工具"}${node.error_code ? "返回了错误。" : "已返回结果。"}`;
    default:
      return "";
  }
}

const ChainNodeDetail = defineComponent({
  props: {
    ...scopeProps,
    nodeId: { type: String, required: true },
    branchId: { type: String, required: true },
    headId: String,
  },
  emits: { loaded: (_node: ChainNode) => true },
  setup(props, { emit }) {
    const result = shallowRef<ChainNode | null>(null);
    const error = ref("");
    let request: AbortController | undefined;
    const api = agentManagerApi(props.api);
    async function read() {
      request?.abort();
      const current = new AbortController();
      request = current;
      error.value = "";
      try {
        const node = await api.node({ ...props.scope, branch_id: props.branchId }, props.nodeId, current.signal);
        if (!current.signal.aborted) {
          result.value = node;
          emit("loaded", node);
        }
      } catch {
        if (!current.signal.aborted) error.value = "无法读取节点详情。";
      }
    }
    onMounted(read);
    watch(() => props.headId, read);
    onUnmounted(() => request?.abort());
    return () => {
      const node = result.value;
      const outcome = node && nodeOutcome(node);
      const fields: [string, string | null][] = node ? [
        ["节点", node.node_id], ["父节点", node.parent_node_id], ["轮次", node.turn_id],
        ["运行实例", node.instance_id], ["调用编号", node.call_id], ["工具", node.tool_name],
        ["错误码", node.error_code], ["记录时间", node.recorded_at],
      ] : [];
      return h("section", { "aria-label": "节点详情", class: "agent-chain-detail" }, [
        h("h5", node ? chainNodeLabel(node) : "节点详情"),
        notice(error.value),
        error.value && h("button", { type: "button", onClick: read }, "重试读取节点"),
        !node && !error.value && h("p", "正在读取节点详情…"),
        outcome && h("p", outcome),
        node?.model_text && h("p", { class: "project-agent-session-text" }, node.model_text),
        node?.fork_reason && h("p", node.fork_reason),
        node && h("details", [
          h("summary", "诊断详情"),
          h("dl", fields.flatMap(([label, value]) => value === null ? [] : [
            h("dt", { key: `${label}-label` }, label), h("dd", { key: `${label}-value` }, value),
          ])),
          renderUsage("轮次可见", node.turn_usage),
        ]),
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
    const usage = shallowRef<BranchUsage | null>(null);
    const page = usePage(async (before, signal) => {
      const result = await api.history(props.scope, props.branch.branch_id, before, signal);
      if (before === null && !signal.aborted) usage.value = result.usage;
      return result;
    });
    const selected = ref<string | null>(null);
    const detail = shallowRef<ChainNode | null>(null);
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
    const forkPoint = computed(() => detail.value?.node_id === selected.value
      && detail.value?.fork_reason === null && detail.value.node_id !== endpoint.value?.node_id
      ? detail.value : null);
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
      renderUsage("分支可见", usage.value),
      allNodes.value.length > 0 && h(ActionChainCanvas, {
        nodes: allNodes.value, selected: selected.value, onSelect: select,
      }),
      groups.value.size > 0 && h("ol", { class: "project-agent-session-history", "aria-label": "分支轮次" },
        [...groups.value.entries()].map(([id, members]) => {
          const end = members.find((node) => terminal.has(node.kind));
          const first = members.find((node) => node.kind === "turn_started");
          const chosen = end ?? members[0];
          if (!chosen) return null;
          const at = chosen.recorded_at === null ? null : new Date(chosen.recorded_at);
          return h("li", { key: id }, h("button", {
            type: "button", "aria-pressed": selectedTurn.value === id, onClick: () => select(chosen.node_id),
          }, [
            chainNodeLabel(chosen),
            first && end ? "" : chosen.turn_id ? " · 历史片段" : "",
            at === null || Number.isNaN(at.getTime()) ? "" : " · " + at.toLocaleString("zh-CN"),
          ]));
        })),
      page.data.value.next !== null && h("button", {
        type: "button", disabled: page.loading.value, onClick: () => page.read(true),
      }, "加载更早节点"),
      selectedNode.value && h(ChainNodeDetail, {
        key: selectedNode.value.node_id, api: props.api, scope: props.scope, nodeId: selectedNode.value.node_id,
        branchId: props.branch.branch_id, headId: props.branch.head_node_id ?? undefined,
        onLoaded: (node: ChainNode) => { detail.value = node; },
      }),
      (endpoint.value || forkPoint.value) && props.editable && h("form", {
        key: selected.value ?? undefined,
        class: "project-agent-session-controls",
        onSubmit: (event: SubmitEvent) => {
          const terminal_only = event.submitter?.getAttribute("value") !== "node" && !!endpoint.value;
          const node_id = (terminal_only ? endpoint.value : forkPoint.value)?.node_id;
          if (!node_id) return;
          submit(event, (data) => create.run("project-agent-chain-fork", {
            ...props.scope, branch_id: props.branch.branch_id, node_id, terminal_only,
            name: fieldValue(data, "name"),
          }, (value) => emit("forked", forkedBranch(value, node_id)), true));
        },
      }, [
        h("label", ["分支名称", h("input", { name: "name", maxlength: 128, required: true })]),
        endpoint.value && h("button", { type: "submit", value: "end", disabled: create.busy.value }, "从轮次结尾派生"),
        forkPoint.value && h("button", { type: "submit", value: "node", disabled: create.busy.value }, "从此节点派生"),
      ]),
      notice(create.error.value),
    ]);
  },
});
