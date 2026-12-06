import type { ObserverHost } from "@ghrah/observer-web/host";
import type { PropType } from "vue";
import { defineComponent, h, onMounted, ref } from "vue";
import { AgentActionChain } from "./agent-action-chain.ts";
import type { AgentSession, ManagementApi } from "./api.ts";
import { notice, usePage } from "./controls.ts";
import { AttachmentView } from "./room/attachment-view.ts";
import type { TurnData } from "./room/turn-data.ts";
import { turnStateLabels } from "./room/turn-data.ts";

const sessionProps = {
  host: { type: Object as PropType<ObserverHost>, required: true },
  api: { type: Object as PropType<ManagementApi>, required: true },
  projectId: { type: String, required: true },
  agentId: { type: String, required: true },
} as const;

function sessionLabel(session: AgentSession) {
  if (!session.room) return `${session.name}（独立会话）`;
  return session.room.archived ? `${session.name}（已归档 Room）` : session.name;
}

function turnRow(turn: TurnData, host: ObserverHost, projectId: string, roomId?: string) {
  const at = turn.submitted_at ? new Date(turn.submitted_at) : null;
  const scope = roomId ? { projectId, roomId } : null;
  return h("li", { key: turn.turn_id, class: "project-agent-session-turn" }, [
    h("div", { class: "project-agent-session-meta" }, [
      h("strong", turnStateLabels[turn.state]),
      at && Number.isFinite(at.getTime()) && h("time", { datetime: turn.submitted_at }, at.toLocaleString("zh-CN")),
    ]),
    turn.blocks?.length ? turn.blocks.map((block, key) => block.type === "text"
      ? h("p", { key, class: "project-agent-session-text" }, block.text)
      : scope && h(AttachmentView, { key, host, scope, attachmentId: block.attachment_id, image: block.type === "image" }))
      : h("p", { class: "project-agent-session-text" }, turn.text),
    turn.reply && h("div", [
      h("strong", "Agent 回复"), h("p", { class: "project-agent-session-text" }, turn.reply.text),
    ]),
    turn.error && h("p", { class: "project-agent-session-meta" }, `结果 ${turn.error}`),
  ]);
}

const SessionHistory = defineComponent({
  props: {
    ...sessionProps,
    session: { type: Object as PropType<AgentSession>, required: true },
  },
  setup(props) {
    const history = usePage((before, signal) => props.api.agentSessionHistory(
      props.projectId, props.agentId, props.session.session_id, before, signal,
    ));
    onMounted(() => { void history.read(); });
    return () => h("section", {
      class: "project-agent-session-history", "aria-label": "会话历史", "aria-busy": history.loading.value,
    }, [
      h("div", { class: "project-agent-session-controls" }, [
        h("h5", `正在查看 ${sessionLabel(props.session)}`),
        h("button", { type: "button", disabled: history.loading.value, onClick: () => history.read() }, "刷新历史"),
      ]),
      notice(history.error.value),
      history.loading.value && !history.data.value.items.length && h("p", { role: "status" }, "正在读取会话历史…"),
      !history.loading.value && !history.error.value && !history.data.value.items.length && h("p", "此会话暂无轮次。"),
      history.data.value.items.length > 0 && h("ol", { "aria-label": "会话轮次" }, history.data.value.items.map(
        (turn) => turnRow(turn, props.host, props.projectId, props.session.room?.room_id),
      )),
      history.data.value.next !== null && h("button", {
        type: "button", disabled: history.loading.value, onClick: () => history.read(true),
      }, "加载更早轮次"),
    ]);
  },
});

export const AgentSessions = defineComponent({
  props: {
    ...sessionProps,
    executingSessionId: { type: String as PropType<string | null>, default: null },
    executionKnown: { type: Boolean, required: true },
    actionChainEnabled: Boolean,
  },
  setup(props) {
    const expanded = ref(false);
    const selected = ref("");
    const directory = usePage((cursor, signal) => props.api.agentSessions(props.projectId, props.agentId, cursor, signal));

    function toggle(event: Event) {
      if (!(event.currentTarget instanceof HTMLDetailsElement)) return;
      expanded.value = event.currentTarget.open;
      if (expanded.value && !directory.data.value.items.length && !directory.loading.value) void directory.read();
    }

    return () => {
      const { items, next } = directory.data.value;
      const session = items.find((item) => item.session_id === selected.value);
      const executing = items.find((item) => item.session_id === props.executingSessionId);
      return h("details", { class: "project-agent-sessions", onToggle: toggle }, [
        h("summary", "Session 会话"),
        expanded.value && h("section", { "aria-label": "Session 浏览", "aria-busy": directory.loading.value }, [
          h("p", { role: "status" }, !props.executionKnown ? "当前执行会话未知。"
            : executing ? `当前执行会话 ${sessionLabel(executing)}`
            : props.executingSessionId ? `当前执行会话 ${props.executingSessionId}` : "当前没有执行中的会话。"),
          notice(directory.error.value),
          directory.error.value && h("button", { type: "button", onClick: () => directory.read() }, "重新读取会话目录"),
          directory.loading.value && !items.length && h("p", "正在读取会话目录…"),
          !directory.loading.value && !directory.error.value && !items.length && next === null && h("p", "暂无可查看的会话。"),
          h("div", { class: "project-agent-session-controls" }, [
            items.length > 0 && h("label", ["查看会话", h("select", {
              value: selected.value,
              onChange: (event: Event) => { selected.value = (event.currentTarget as HTMLSelectElement).value; },
            }, [h("option", { value: "" }, "请选择会话"), ...items.map((entry) => h("option", {
              key: entry.session_id, value: entry.session_id,
            }, sessionLabel(entry)))])]),
            next !== null && h("button", {
              type: "button", disabled: directory.loading.value, onClick: () => directory.read(true),
            }, "加载更多会话"),
          ]),
          session && h("section", { key: session.session_id, "aria-label": "Session 详情" }, [
            h(SessionHistory, {
              host: props.host, api: props.api, projectId: props.projectId, agentId: props.agentId, session,
            }),
            props.actionChainEnabled && h(AgentActionChain, {
              api: props.api,
              scope: { project_id: props.projectId, agent_id: props.agentId, session_id: session.session_id },
            }),
          ]),
        ]),
      ]);
    };
  },
});
