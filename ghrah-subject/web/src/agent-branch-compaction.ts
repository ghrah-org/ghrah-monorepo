import type { PropType } from "vue";
import { defineComponent, h, onMounted, onUnmounted, ref, shallowRef, watch } from "vue";
import type { BranchCompactionStatus, BranchScope, BranchUsage, CompactionReceipt } from "./agent-manager-client.ts";
import { agentManagerApi, compaction } from "./agent-manager-client.ts";
import type { ManagementApi } from "./api.ts";
import { notice, useCommands } from "./controls.ts";

function pending(request: CompactionReceipt | null | undefined) {
  return request?.state === "queued" || request?.state === "running";
}

function outcome(request: CompactionReceipt | null | undefined) {
  switch (request?.state) {
    case "queued": return "已排队，等待当前分支可用。";
    case "running": return "正在压缩分支上下文…";
    case "done": return request.outcome === "compacted"
      ? "分支上下文已压缩。" : "当前没有可压缩的历史，或摘要未缩短上下文。";
  }
}

const automaticStates = {
  running: "正在自动压缩",
  compacted: "自动压缩已采用",
  unchanged: "自动压缩保留原输入",
  failed: "自动压缩失败",
  interrupted: "自动压缩已中断",
} as const;

const reasons: Readonly<Record<string, string>> = {
  NO_COMPRESSIBLE_HISTORY: "没有可压缩的历史",
  SUMMARY_OVER_BUDGET: "摘要仍超出输入预算",
  SUMMARY_NOT_SHORTER: "摘要未缩短输入",
  CONTEXT_INTERRUPTED: "原轮次已暂停或结束",
};

export function renderUsage(label: string, row: BranchUsage | null | undefined) {
  if (!row) return null;
  const tokens = row.inputTokens !== null && row.outputTokens !== null
    ? `输入 ${row.inputTokens}、输出 ${row.outputTokens} Token` : "暂无 Token 计量";
  return h("p", `${label}用量 · ${tokens}（${row.measuredCalls}/${row.calls} 次调用有计量）`);
}

function budgetLine(budget: NonNullable<BranchCompactionStatus["budget"]>) {
  const inputLimit = budget.windowTokens === null ? 0 : budget.windowTokens - budget.reservedOutputTokens;
  const tokenBudget = budget.inputTokens !== null && inputLimit > 0
    ? `占用 ${(100 * budget.inputTokens / inputLimit).toFixed(1)}% · 估算输入 ${budget.inputTokens}/${inputLimit} Token · 总窗口 ${budget.windowTokens}，输出预留 ${budget.reservedOutputTokens}`
    : "模型窗口占用未知";
  const endpoint = budget.modelEndpoint ? `（${budget.modelEndpoint}）` : "";
  return `最近一次预算预检${endpoint} · ${tokenBudget} · IPC ${budget.encodedBytes}/${budget.ipcLimitBytes} 字节`;
}

export const BranchCompaction = defineComponent({
  props: {
    api: { type: Object as PropType<ManagementApi>, required: true },
    scope: { type: Object as PropType<BranchScope>, required: true },
    expectedHead: { type: String, required: true },
    refreshVersion: { type: Number, required: true },
    editable: Boolean,
  },
  emits: { settled: () => true },
  setup(props, { emit }) {
    const status = shallowRef<BranchCompactionStatus | null>(null);
    const reading = ref(false);
    const readError = ref("");
    const lifetime = new AbortController();
    const api = agentManagerApi(props.api);
    const command = useCommands(props.api, read);
    let timer: number | undefined;

    onMounted(() => { void read(); });
    watch(() => [props.expectedHead, props.refreshVersion], () => { void read(); });
    onUnmounted(() => {
      lifetime.abort();
      window.clearTimeout(timer);
    });

    async function read() {
      if (reading.value) return;
      reading.value = true;
      window.clearTimeout(timer);
      readError.value = "";
      try {
        const result = await api.branchCompactionStatus(props.scope, lifetime.signal);
        if (lifetime.signal.aborted) return;
        const previous = status.value;
        status.value = result;
        if (previous?.summary?.nodeId !== result.summary?.nodeId && previous !== null) emit("settled");
        if (pending(result.request) || result.automatic?.state === "running") {
          timer = window.setTimeout(read, 750);
        }
      } catch {
        if (!lifetime.signal.aborted) readError.value = "暂时无法读取分支压缩进度。";
      } finally {
        reading.value = false;
      }
    }

    function requestCompaction() {
      void command.run(
        "project-agent-branch-compact", { ...props.scope, expected_head: props.expectedHead },
        (value) => {
          const request = compaction(value, props.scope);
          if (status.value) status.value = { ...status.value, request };
        }, true,
      );
    }

    return () => {
      const current = status.value;
      const message = outcome(current?.request);
      const automatic = current?.automatic;
      const summary = current?.summary;
      return h("section", { "aria-label": "分支上下文压缩", "aria-busy": reading.value }, [
        h("div", { class: "project-agent-session-controls" }, [
          props.editable && h("button", {
            type: "button", disabled: !current || reading.value || command.busy.value || pending(current.request),
            onClick: requestCompaction,
          }, "压缩所选分支"),
          message && h("span", { role: "status" }, message),
        ]),
        summary && h("p", `摘要已覆盖至投递序号 ${summary.throughSequence}。`),
        summary?.modelEndpoint && h("p", `摘要模型端点 · ${summary.modelEndpoint}`),
        automatic && h("p", { "aria-live": "polite" },
          `${automaticStates[automatic.state]}${automatic.reason ? `（${reasons[automatic.reason] ?? automatic.reason}）` : ""}。`),
        current?.budget && h("p", budgetLine(current.budget)),
        renderUsage("本分支实际对话", current?.usage.dialogue),
        renderUsage("本分支实际压缩", current?.usage.compaction),
        current?.request?.state === "failed" && notice(`分支压缩未完成（${current.request.error}）。`),
        notice(command.error.value),
        notice(readError.value),
        readError.value && h("button", { type: "button", onClick: read }, "重新读取压缩进度"),
      ]);
    };
  },
});
