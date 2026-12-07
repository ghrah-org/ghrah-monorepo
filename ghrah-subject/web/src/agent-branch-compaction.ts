import type { PropType } from "vue";
import { defineComponent, h, onMounted, onUnmounted, ref, shallowRef, watch } from "vue";
import type { BranchCompactionStatus, BranchScope, CompactionReceipt } from "./agent-manager-client.ts";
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

export const BranchCompaction = defineComponent({
  props: {
    api: { type: Object as PropType<ManagementApi>, required: true },
    scope: { type: Object as PropType<BranchScope>, required: true },
    expectedHead: { type: String, required: true },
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
    watch(() => props.expectedHead, () => { void read(); });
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
        if (pending(result.request)) timer = window.setTimeout(read, 750);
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
          status.value = { request, summary: status.value?.summary ?? null };
        }, true,
      );
    }

    return () => {
      const current = status.value;
      const message = outcome(current?.request);
      return h("section", { "aria-label": "分支上下文压缩", "aria-busy": reading.value }, [
        h("div", { class: "project-agent-session-controls" }, [
          props.editable && h("button", {
            type: "button", disabled: !current || reading.value || command.busy.value || pending(current.request),
            onClick: requestCompaction,
          }, "压缩所选分支"),
          message && h("span", { role: "status" }, message),
        ]),
        current?.summary && h("p", `摘要已覆盖至投递序号 ${current.summary.throughSequence}。`),
        current?.request?.state === "failed" && notice(`分支压缩未完成（${current.request.error}）。`),
        notice(command.error.value),
        notice(readError.value),
        readError.value && h("button", { type: "button", onClick: read }, "重新读取压缩进度"),
      ]);
    };
  },
});
