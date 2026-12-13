import type { ObserverHost } from "@ghrah/observer-web/host";
import type { PropType } from "vue";
import { defineComponent, h, onMounted, onUnmounted, ref, shallowRef, watch } from "vue";
import { agentManagerApi, nodeLabels, type BranchScope, type ChainTurn } from "./agent-manager-client.ts";
import { renderUsage } from "./agent-branch-compaction.ts";
import type { ManagementApi } from "./api.ts";
import { notice } from "./controls.ts";
import { AttachmentView } from "./room/attachment-view.ts";
import { turnStateLabels } from "./room/turn-data.ts";

export function elapsed(start: string | null, end: string | null, now: number): string | null {
  if (start === null) return null;
  const seconds = Math.floor(((end === null ? now : Date.parse(end)) - Date.parse(start)) / 1000);
  if (!Number.isFinite(seconds)) return null;
  if (seconds < 60) return `${Math.max(0, seconds)} 秒`;
  return `${Math.floor(seconds / 60)} 分 ${seconds % 60} 秒`;
}

export function timeLabel(at: string | null | undefined): string {
  if (!at || !Number.isFinite(Date.parse(at))) return "暂无记录";
  return new Date(at).toLocaleString("zh-CN", { hour12: false });
}

export const ChainTurnDetail = defineComponent({
  props: {
    api: { type: Object as PropType<ManagementApi>, required: true },
    host: { type: Object as PropType<ObserverHost>, required: true },
    scope: { type: Object as PropType<BranchScope>, required: true },
    turnId: { type: String, required: true },
    headId: { type: String, required: true },
    roomName: String,
    refreshVersion: Number,
  },
  emits: { selectNode: (_id: string) => true },
  setup(props, { emit }) {
    const current = shallowRef<ChainTurn>();
    const now = ref(Date.now());
    const error = ref("");
    const loading = ref(false);
    const stepsOpen = ref(false);
    const api = agentManagerApi(props.api);
    let controller: AbortController | undefined;
    let timer: number | undefined;
    let clock: number | undefined;
    let disposed = false;

    const live = (state: ChainTurn["state"] | undefined) =>
      state === "processing" || state === "pausing" || state === "pending" ||
      state === "paused" || state === "resume_queued";

    async function read(older = false) {
      window.clearTimeout(timer);
      controller?.abort();
      const next = new AbortController();
      controller = next;
      const before = older ? current.value?.next : undefined;
      loading.value = true;
      error.value = "";
      try {
        const result = await api.turn(props.scope, props.turnId, next.signal, before ?? undefined);
        if (next.signal.aborted) return;
        const previous = current.value;
        if (older && previous) {
          current.value = { ...result, steps: [...result.steps, ...previous.steps] };
        } else if (previous && result.steps.some((step) => previous.steps.some((item) => step.event_id === item.event_id))) {
          const ids = new Set(result.steps.map((step) => step.event_id));
          current.value = { ...result, next: previous.next,
            steps: [...previous.steps.filter((step) => !ids.has(step.event_id)), ...result.steps] };
        } else {
          current.value = result;
        }
      } catch {
        if (!next.signal.aborted) error.value = "暂时无法读取这个轮次。";
      } finally {
        if (!next.signal.aborted && !disposed) {
          loading.value = false;
          if (live(current.value?.state)) timer = window.setTimeout(() => { void read(); }, 1200);
        }
      }
    }

    onMounted(() => {
      void read();
      clock = window.setInterval(() => { now.value = Date.now(); }, 1000);
    });
    watch(() => [props.headId, props.refreshVersion], () => { void read(); });
    onUnmounted(() => {
      disposed = true;
      controller?.abort();
      window.clearTimeout(timer);
      window.clearInterval(clock);
    });

    function stepList(turn: ChainTurn) {
      return h("div", { class: "ac-turn-steps" }, [
        turn.next && h("button", { type: "button", disabled: loading.value,
          onClick: () => read(true) }, "加载更早步骤"),
        turn.steps.length === 0 && h("p", "暂无已记录的步骤。"),
        h("ol", turn.steps.map((step) => {
          const label = [nodeLabels[step.kind] ?? step.kind, step.tool_name && " · " + step.tool_name];
          const origin = [
            step.iteration !== null && `第 ${step.iteration + 1} 次迭代`,
            step.attempt !== null && `第 ${step.attempt} 次尝试`,
            step.tool_position !== null && `工具 ${step.tool_position + 1}`,
            step.consumption !== null && `消息 ${step.consumption + 1}`,
          ].filter(Boolean).join(" · ");
          const nodeId = step.node_id;
          return h("li", { key: step.event_id }, [
            nodeId ? h("button", {
              type: "button", class: "ac-step-link", onClick: () => emit("selectNode", nodeId),
            }, label) : h("span", label),
            origin && h("span", { class: "ac-muted" }, origin),
            h("time", { datetime: step.recorded_at }, timeLabel(step.recorded_at)),
            step.error_code && h("span", { class: "ac-step-error" }, step.error_code),
            step.output && h("p", { class: "project-agent-session-text" }, step.output),
          ]);
        })),
      ]);
    }

    return () => {
      const turn = current.value;
      if (!turn) return h("section", { class: "ac-inspector", "aria-label": "轮次详情" }, [
        h("h5", "轮次详情"), notice(error.value),
        error.value ? h("button", { type: "button", onClick: () => read() }, "重试读取轮次") : h("p", "正在读取轮次…"),
      ]);
      const done = turn.state === "completed";
      const state = turn.state === "clipped" ? "在分叉点截断" : turnStateLabels[turn.state];
      const duration = turn.state === "clipped" ? null : elapsed(turn.started_at, turn.finished_at, now.value);
      const roomScope = turn.room_id ? { projectId: props.scope.project_id, roomId: turn.room_id } : null;
      const origin = turn.senderIsAgent ? "Agent 消息" : turn.room_id ? (props.roomName ?? "Room 消息") : "独立分支输入";
      return h("section", { class: "ac-inspector", "aria-label": "轮次详情" }, [
        h("header", [
          h("h5", "轮次详情"), h("span", { class: "project-status-chip" }, state),
          duration !== null && h("span", { class: "ac-muted" }, (live(turn.state) ? "已耗时 " : "耗时 ") + duration),
        ]),
        notice(error.value),
        error.value && h("button", { type: "button", onClick: () => read() }, "重试读取轮次"),
        h("div", { class: "ac-turn-dialogue" }, [
          h("article", [
            h("h6", "触发输入"),
            h("p", { class: "ac-muted" }, origin + " · " + timeLabel(turn.submitted_at)),
            ...(turn.blocks.length ? turn.blocks.map((block, key) => block.type === "text"
              ? h("p", { key, class: "project-agent-session-text" }, block.text)
              : roomScope && h(AttachmentView, { key, host: props.host, scope: roomScope,
                attachmentId: block.attachment_id, image: block.type === "image" }))
              : [h("p", { class: "project-agent-session-text" }, turn.text || "暂无可读文本")]),
          ]),
          done && h("article", [h("h6", "最终回复"),
            h("p", { class: "project-agent-session-text" }, turn.reply ?? "这条通知没有回复。")]),
        ]),
        turn.state === "clipped" && h("p", "仅显示分叉点之前已记录的步骤。"),
        !done && h("p", { role: "status" },
          `工具调用 · 已完成 ${turn.calls.completed} · 进行中 ${turn.calls.running} · 等待 ${turn.calls.pending} · 已收待采用 ${turn.received_count}`),
        renderUsage("本轮", turn.usage),
        done
          ? h("details", { open: stepsOpen.value, onToggle: (event: Event) => {
              stepsOpen.value = (event.target as HTMLDetailsElement).open;
            } }, [h("summary", "步骤与中间输出"), stepsOpen.value && stepList(turn)])
          : stepList(turn),
      ]);
    };
  },
});
