import type { PropType } from "vue";
import { defineComponent, h, onMounted, onUnmounted, ref, shallowRef } from "vue";
import { agentManagerApi, compaction } from "./agent-manager-client.ts";
import type { CompactionReceipt, SessionScope } from "./agent-manager-client.ts";
import type { ManagementApi } from "./api.ts";
import { notice, useCommands } from "./controls.ts";

export const ContextCompaction = defineComponent({
  props: {
    api: { type: Object as PropType<ManagementApi>, required: true },
    scope: { type: Object as PropType<SessionScope>, required: true },
    instanceId: { type: String as PropType<string | null>, default: null },
    initialReceipt: Object as PropType<CompactionReceipt>,
  },
  emits: { receipt: (_value: CompactionReceipt) => true },
  setup(props, { emit }) {
    const receipt = shallowRef(props.initialReceipt);
    const readError = ref("");
    const lifetime = new AbortController();
    const api = agentManagerApi(props.api);
    const command = useCommands(props.api, async () => {});
    let timer: number | undefined;
    onUnmounted(() => {
      lifetime.abort();
      window.clearTimeout(timer);
    });

    function update(value: CompactionReceipt) {
      receipt.value = value;
      emit("receipt", value);
      if (value.state === "running") timer = window.setTimeout(poll, 750);
    }

    async function poll() {
      if (receipt.value?.state !== "running") return;
      readError.value = "";
      try {
        const value = await api.compactionStatus(props.scope, receipt.value.requestId, lifetime.signal);
        if (!lifetime.signal.aborted) update(value);
      } catch {
        if (!lifetime.signal.aborted) readError.value = "暂时无法读取压缩进度。";
      }
    }

    onMounted(() => { void poll(); });
    return () => {
      const value = receipt.value;
      return h("section", { "aria-label": "上下文压缩" }, [
        h("div", { class: "project-agent-session-controls" }, [
          h("button", {
            type: "button",
            disabled: !props.instanceId || command.busy.value || value?.state === "running",
            onClick: () => {
              const instance_id = props.instanceId;
              if (instance_id) void command.run(
                "project-agent-context-compact", { ...props.scope, instance_id },
                (result) => update(compaction(result, props.scope)), true,
              );
            },
          }, "压缩上下文"),
          value?.state === "running" && h("span", { role: "status" }, "正在压缩上下文…"),
          value?.state === "done" && h("span", { role: "status" }, value.outcome === "compacted"
            ? "上下文已压缩。" : "当前没有可压缩的历史，或摘要未缩短上下文。"),
          !props.instanceId && !value && h("span", "Agent 运行且空闲时可压缩。"),
        ]),
        notice(command.error.value),
        value?.state === "failed" && notice(`压缩未完成（${value.error}）。`),
        notice(readError.value),
        readError.value && h("button", { type: "button", onClick: poll }, "重新读取压缩进度"),
      ]);
    };
  },
});
