import type { ObserverHost } from "@ghrah/observer-web/host";
import type { PropType } from "vue";
import { defineComponent, h, onMounted, ref } from "vue";
import { AgentActionChain } from "./agent-action-chain.ts";
import { createdContext } from "./agent-manager-client.ts";
import type { CompactionReceipt } from "./agent-manager-client.ts";
import { ContextCompaction } from "./agent-context-compaction.ts";
import type { AgentSession, ManagementApi } from "./api.ts";
import { fieldValue, notice, submit, useCommands, usePage } from "./controls.ts";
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
    contextEditable: Boolean,
    roomDefaultBranchEditable: Boolean,
    branchConfigurationEnabled: Boolean,
    branchConfigurationEditable: Boolean,
    branchCompactionEnabled: Boolean,
    branchCompactionEditable: Boolean,
    idleInstanceId: { type: String as PropType<string | null>, default: null },
  },
  setup(props) {
    const expanded = ref(false);
    const selected = ref("");
    const directory = usePage((cursor, signal) => props.api.agentSessions(props.projectId, props.agentId, cursor, signal));

    const created = ref<AgentSession[]>([]);
    const receipts = new Map<string, CompactionReceipt>();
    const create = useCommands(props.api, () => directory.read());
    const pendingName = ref("");

    function toggle(event: Event) {
      if (!(event.currentTarget instanceof HTMLDetailsElement)) return;
      expanded.value = event.currentTarget.open;
      if (expanded.value && !directory.data.value.items.length && !directory.loading.value) void directory.read();
    }

    return () => {
      const { items: loaded, next } = directory.data.value;
      const items = [...loaded, ...created.value.filter((item) => !loaded.some(
        (entry) => entry.session_id === item.session_id,
      ))];
      const session = items.find((item) => item.session_id === selected.value);
      const executing = items.find((item) => item.session_id === props.executingSessionId);
      const scope = session && {
        project_id: props.projectId, agent_id: props.agentId, session_id: session.session_id,
      };
      const contextEditable = props.contextEditable && !session?.room?.archived;
      return h("details", { class: "project-agent-sessions", onToggle: toggle }, [
        h("summary", "Session 会话"),
        expanded.value && h("section", { "aria-label": "Session 浏览", "aria-busy": directory.loading.value }, [
          h("p", { role: "status" }, !props.executionKnown ? "当前执行会话未知。"
            : executing ? `当前执行会话 ${sessionLabel(executing)}`
            : props.executingSessionId ? `当前执行会话 ${props.executingSessionId}` : "当前没有执行中的会话。"),
          props.contextEditable && h("form", {
            class: "project-agent-session-controls",
            onSubmit: (event: Event) => submit(event, (data) => create.run("project-agent-context-create", {
              project_id: props.projectId, agent_id: props.agentId, name: fieldValue(data, "name"),
            }, (value) => {
              const session = createdContext(value);
              created.value = [...created.value, session];
              selected.value = session.session_id;
              pendingName.value = "";
            }, true)),
          }, [
            h("label", ["上下文名称", h("input", {
              name: "name", maxlength: 128, required: true, value: pendingName.value,
              onInput: (event: Event) => { pendingName.value = (event.currentTarget as HTMLInputElement).value; },
            })]),
            h("button", { type: "submit", disabled: create.busy.value }, "新建上下文"),
          ]),
          notice(create.error.value),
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
          session && scope && h("section", { key: session.session_id, "aria-label": "Session 详情" }, [
            props.actionChainEnabled && h(AgentActionChain, {
              host: props.host, api: props.api, scope, editable: contextEditable,
              roomId: session.room?.room_id,
              roomDefaultBranchEditable: props.roomDefaultBranchEditable && !session.room?.archived,
              configurationEnabled: props.branchConfigurationEnabled,
              configurationEditable: props.branchConfigurationEditable && !session.room?.archived,
              compactionEnabled: props.branchCompactionEnabled,
              compactionEditable: props.branchCompactionEditable && !session.room?.archived,
            }),
            h(SessionHistory, {
              host: props.host, api: props.api, projectId: props.projectId, agentId: props.agentId, session,
            }),
            (!props.branchCompactionEditable && contextEditable || receipts.has(session.session_id)) && h(ContextCompaction, {
              api: props.api, scope, instanceId: contextEditable ? props.idleInstanceId : null,
              initialReceipt: receipts.get(session.session_id),
              onReceipt: (receipt) => { receipts.set(session.session_id, receipt); },
            }),
          ]),
        ]),
      ]);
    };
  },
});
