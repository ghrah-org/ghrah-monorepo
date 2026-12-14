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
  SUMMARY_INPUT_TOO_LARGE: "最早的待压缩内容超过摘要模型窗口或传输预算",
  MODEL_INCOMPLETE: "摘要未生成完整，请检查摘要输出上限",
  MODEL_CONFIGURATION_UNAVAILABLE: "无法使用当前摘要模型配置",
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

function budgetView(budget: NonNullable<BranchCompactionStatus["budget"]>) {
  const limit = budget.windowTokens === null ? 0 : budget.windowTokens - budget.reservedOutputTokens;
  const percent = budget.inputTokens !== null && limit > 0 ? 100 * budget.inputTokens / limit : null;
  const estimate = percent === null ? "模型窗口占用未知" :
    `${percent.toFixed(1)}% · ${budget.inputTokens} / ${limit} Token`;
  return h("div", { class: "ac-budget", "aria-label": "分支上下文占用" }, [
    h("p", [h("strong", "估算占用"), " · " + estimate]),
    percent !== null && h("div", { class: "ac-budget-track" }, [
      h("meter", { min: 0, max: 100, value: Math.min(100, percent), "aria-label": "估算上下文占用百分比" }),
      budget.threshold !== null && h("i", { class: "ac-budget-threshold", "aria-hidden": "true",
        style: { insetInlineStart: budget.threshold + "%" } }),
    ]),
    h("p", { class: "ac-muted" }, [
      budget.windowTokens !== null ? `总窗口 ${budget.windowTokens} · 输出预留 ${budget.reservedOutputTokens}` : "总窗口暂无数据",
      budget.threshold !== null && " · 自动压缩阈值 " + budget.threshold + "%",
      budget.observedAt && " · 估算于 " + new Date(budget.observedAt).toLocaleString("zh-CN"),
    ]),
  ]);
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
        current && h("p", { class: "ac-muted" }, "当前模型端点 · " + (current.modelEndpoint ?? "未配置")),
        current?.budget ? budgetView(current.budget) : h("p", { class: "ac-muted" }, "暂无上下文占用估算"),
        renderUsage("本分支实际对话", current?.usage.dialogue),
        renderUsage("本分支实际压缩", current?.usage.compaction),
        current?.request?.state === "failed" && notice(`分支压缩未完成（${reasons[current.request.error ?? ""] ?? current.request.error}）。`),
        notice(command.error.value),
        notice(readError.value),
        readError.value && h("button", { type: "button", onClick: read }, "重新读取压缩进度"),
      ]);
    };
  },
});
