import type { ObserverHost } from "@ghrah/observer-web/host";
import type { PropType, SlotsType, VNodeChild } from "vue";
import { computed, defineComponent, h, onMounted, onUnmounted, ref, shallowRef, watch } from "vue";
import { BranchHistory } from "./agent-action-chain.ts";
import { BranchCompaction } from "./agent-branch-compaction.ts";
import { BranchConfigurationEditor } from "./agent-branch-configuration.ts";
import { agentManagerApi, branchRecord } from "./agent-manager-client.ts";
import type { ChainBranch, DirectoryBranch } from "./agent-manager-client.ts";
import type { AgentSession, ManagementApi } from "./api.ts";
import { errorText, fieldValue, notice, submit, useCommands, usePage } from "./controls.ts";
import { AttachmentView } from "./room/attachment-view.ts";
import type { TurnData } from "./room/turn-data.ts";
import { turnStateLabels } from "./room/turn-data.ts";

const sessionProps = {
  host: { type: Object as PropType<ObserverHost>, required: true },
  api: { type: Object as PropType<ManagementApi>, required: true },
  projectId: { type: String, required: true },
  agentId: { type: String, required: true },
} as const;

export interface AgentSessionSections {
  configuration: VNodeChild;
  sessions: VNodeChild;
  usesBranch: boolean;
}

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
    branchId: String,
  },
  setup(props) {
    const history = usePage((before, signal) => props.api.agentSessionHistory(
      props.projectId, props.agentId, props.session.session_id, before, signal, props.branchId,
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
    branchUpdateEnabled: Boolean,
    branchConfigurationEnabled: Boolean,
    branchConfigurationEditable: Boolean,
    branchCompactionEnabled: Boolean,
    branchCompactionEditable: Boolean,
    modelNames: { type: Array as PropType<string[] | null>, default: null },
    refreshVersion: { type: Number, required: true },
  },
  slots: Object as SlotsType<{ default: AgentSessionSections }>,
  setup(props, { slots }) {
    const agent = { project_id: props.projectId, agent_id: props.agentId };
    const api = agentManagerApi(props.api);
    const sessions = usePage((cursor, signal) => props.api.agentSessions(props.projectId, props.agentId, cursor, signal));
    const branches = usePage((cursor, signal) => api.branchDirectory(agent, cursor, signal));
    const selectedSession = ref("");
    const selectedBranch = ref("");
    const retained = shallowRef<DirectoryBranch>();
    const lifetime = new AbortController();
    const routeError = ref("");
    const savingDefault = ref(false);
    const renaming = ref(false);
    const archiving = ref(false);
    const refreshing = ref(0);
    const creating = ref(false);
    let refreshController: AbortController | undefined;

    const branchItems = computed(() => {
      const items = new Map(branches.data.value.items.map((item) => [item.branch_id, item]));
      if (retained.value && !items.has(retained.value.branch_id)) {
        items.set(retained.value.branch_id, retained.value);
      }
      return [...items.values()];
    });
    const branch = computed(() => {
      const list = branchItems.value;
      return list.find((item) => item.branch_id === selectedBranch.value)
        ?? list.find((item) => !item.archived && item.delivery?.active && roomDefault(item))
        ?? list.find((item) => !item.archived) ?? list[0];
    });
    const scope = computed(() => branch.value && {
      ...agent, session_id: branch.value.session_id, branch_id: branch.value.branch_id,
    });

    function roomDefault(item: DirectoryBranch): boolean {
      return item.delivery != null &&
        (item.delivery.defaultBranchId === item.branch_id || (item.delivery.defaultBranchId === null && item.is_main));
    }

    function remember(next: DirectoryBranch, select = false) {
      const page = branches.data.value;
      branches.data.value = { ...page, items: page.items.map((item) => item.branch_id === next.branch_id ? next : item) };
      if (select || branch.value?.branch_id === next.branch_id) retained.value = next;
      if (select) selectedBranch.value = next.branch_id;
    }

    async function refreshBranches() {
      refreshController?.abort();
      const controller = new AbortController();
      refreshController = controller;
      const previous = branch.value;
      if (previous) {
        selectedBranch.value = previous.branch_id;
        retained.value = previous;
      }
      await branches.read();
      if (controller.signal.aborted || !previous || branch.value?.branch_id !== previous.branch_id) return;
      if (!branches.data.value.items.some((row) => row.branch_id === previous.branch_id)) {
        try {
          const result = await api.branches({ ...agent, session_id: previous.session_id }, controller.signal);
          const current = result.items.find((item) => item.branch_id === previous.branch_id);
          if (controller.signal.aborted || branch.value?.branch_id !== previous.branch_id) return;
          if (current) remember({ ...previous, ...current, delivery: result.delivery });
          else retained.value = undefined;
        } catch (error) {
          if (!controller.signal.aborted) routeError.value = errorText(error, "无法刷新当前分支。");
        }
      }
      if (!controller.signal.aborted) refreshing.value += 1;
    }

    const commands = useCommands(props.api, refreshBranches);
    onMounted(() => { void (props.actionChainEnabled ? branches.read() : sessions.read()); });
    onUnmounted(() => { lifetime.abort(); refreshController?.abort(); });
    watch(() => props.refreshVersion, () => {
      void (props.actionChainEnabled ? refreshBranches() : sessions.read());
    });
    watch(() => branch.value?.branch_id, () => {
      renaming.value = false;
      archiving.value = false;
      routeError.value = "";
    });

    async function setRoomDefault(target: DirectoryBranch) {
      const room = target.delivery;
      if (!room?.active || target.archived || savingDefault.value) return;
      selectedBranch.value = target.branch_id;
      savingDefault.value = true;
      routeError.value = "";
      try {
        await props.host.request("/api/project-room/default-branch", "POST", {
          body: { ...agent, room_id: room.roomId, branch_id: target.branch_id, expected_revision: room.revision },
          signal: lifetime.signal,
        });
      } catch (error) {
        if (!lifetime.signal.aborted) routeError.value = errorText(error, "无法确认 Room 默认分支，请刷新后核对。");
      } finally {
        if (!lifetime.signal.aborted) await refreshBranches();
        savingDefault.value = false;
      }
    }

    function branchLabel(item: DirectoryBranch) {
      return [item.name, item.delivery?.name, item.archived ? "已归档" : null].filter(Boolean).join(" · ");
    }

    function legacyHistory() {
      const choices = sessions.data.value.items;
      const session = choices.find((item) => item.session_id === selectedSession.value);
      return h("section", { class: "project-agent-block", "aria-label": "Session 浏览" }, [
        h("h4", "会话历史"),
        choices.length > 0 && h("label", ["查看会话", h("select", {
          value: selectedSession.value,
          onChange: (event: Event) => { selectedSession.value = (event.target as HTMLSelectElement).value; },
        }, [h("option", { value: "" }, "请选择会话"),
          ...choices.map((entry) => h("option", { key: entry.session_id, value: entry.session_id }, sessionLabel(entry)))])]),
        notice(sessions.error.value),
        sessions.error.value && h("button", { type: "button", onClick: () => sessions.read() }, "重新读取会话目录"),
        sessions.data.value.next !== null && h("button", { type: "button", onClick: () => sessions.read(true) }, "加载更多会话"),
        session && h(SessionHistory, { ...agentProps(), key: session.session_id, session }),
      ]);
    }

    function agentProps() {
      return { host: props.host, api: props.api, projectId: props.projectId, agentId: props.agentId };
    }

    function branchActions(target: DirectoryBranch) {
      const address = { ...agent, session_id: target.session_id, branch_id: target.branch_id };
      const canUpdate = props.branchUpdateEnabled && !target.archived && !target.delivery?.archived;
      const currentDefault = roomDefault(target);
      return [
        h("div", { class: "project-agent-session-controls" }, [
          target.delivery && h("span", { role: "status" }, currentDefault ? "Room 默认分支 · " + target.name :
            "Room 默认分支 · " + (branchItems.value.find((row) =>
              row.session_id === target.session_id && roomDefault(row))?.name ?? "请加载对应分支")),
          target.delivery?.active && props.roomDefaultBranchEditable && !target.archived &&
            h("button", {
              type: "button", disabled: savingDefault.value || currentDefault || branches.loading.value,
              onClick: () => setRoomDefault(target),
            }, "设为 Room 默认分支"),
          canUpdate && h("button", { type: "button", disabled: commands.busy.value,
            onClick: () => { renaming.value = !renaming.value; archiving.value = false; } }, "重命名分支"),
          canUpdate && h("button", { type: "button", disabled: commands.busy.value || currentDefault,
            onClick: () => { archiving.value = !archiving.value; renaming.value = false; } }, "归档分支"),
        ]),
        renaming.value && canUpdate && h("form", { class: "project-agent-session-controls",
          onSubmit: (event: Event) => submit(event, (data) => commands.run("project-agent-branch-update", {
            ...address, name: fieldValue(data, "name"), expected_name: target.name,
          }, (value) => { remember({ ...target, ...branchRecord(value, address) }); renaming.value = false; })),
        }, [
          h("label", ["新的分支名称", h("input", { name: "name", maxLength: 128, required: true, defaultValue: target.name })]),
          h("button", { type: "submit", disabled: commands.busy.value }, "保存分支名称"),
        ]),
        archiving.value && canUpdate && !currentDefault && h("div", { class: "project-agent-session-controls" }, [
          h("p", "归档后保留分支历史，停止接收新消息。"),
          h("button", { type: "button", disabled: commands.busy.value,
            onClick: () => commands.run("project-agent-branch-update", { ...address, archive: true },
              (value) => { remember({ ...target, ...branchRecord(value, address) }); archiving.value = false; }),
          }, "确认归档分支"),
        ]),
      ];
    }

    return () => {
      if (!props.actionChainEnabled) return slots.default?.({
        configuration: null, sessions: legacyHistory(), usesBranch: false,
      });
      const target = branch.value;
      const address = scope.value;
      const canEdit = !!target && !target.archived && !target.delivery?.archived;
      const configuration = props.branchConfigurationEnabled && target && address && h(BranchConfigurationEditor, {
        key: target.branch_id, api: props.api, scope: address, branchId: target.branch_id,
        expectedHead: target.head_node_id, modelNames: props.modelNames,
        editable: canEdit && props.branchConfigurationEditable,
        onObserved: (head) => { if (head !== target.head_node_id) remember({ ...target, head_node_id: head }); },
      });
      const executing = branchItems.value.find((item) => item.session_id === props.executingSessionId);
      const body = h("section", { class: "project-agent-block agent-chain project-agent-stack", "aria-label": "ActionChain" }, [
        h("h4", "ActionChain"),
        h("p", { role: "status" }, !props.executionKnown ? "当前执行范围未知。" :
          props.executingSessionId ? (executing?.delivery ? "当前执行房间 · " + executing.delivery.name : "有轮次正在执行。") :
            "当前没有执行中的轮次。"),
        h("div", { class: "project-agent-session-controls" }, [
          branchItems.value.length > 0 && h("label", ["分支", h("select", {
            value: target?.branch_id ?? "",
            onChange: (event: Event) => { selectedBranch.value = (event.target as HTMLSelectElement).value; },
          }, branchItems.value.map((item) =>
            h("option", { value: item.branch_id, key: item.branch_id }, branchLabel(item))))]),
          h("button", { type: "button", disabled: branches.loading.value, onClick: refreshBranches }, "刷新 ActionChain"),
          branches.data.value.next !== null && h("button", { type: "button", disabled: branches.loading.value,
            onClick: () => branches.read(true) }, "加载更多分支"),
          props.contextEditable && h("button", { type: "button",
            onClick: () => { creating.value = !creating.value; } }, "新建分支"),
        ]),
        creating.value && props.contextEditable && h("form", { class: "project-agent-session-controls",
          onSubmit: (event: Event) => submit(event, (data) => commands.run("project-agent-context-create", {
            ...agent, name: fieldValue(data, "name"), named_branch: true,
          }, (value) => {
            const created = branchRecord(value);
            remember({ ...created, sessionName: created.name, delivery: null }, true);
            creating.value = false;
          }, true)),
        }, [
          h("label", ["新分支名称", h("input", { name: "name", maxLength: 128, required: true })]),
          h("button", { type: "submit", disabled: commands.busy.value }, "创建空白分支"),
        ]),
        notice(branches.error.value), notice(routeError.value), notice(commands.error.value),
        !target && h("p", branches.loading.value ? "正在读取分支目录…" : "该 Agent 暂无分支记录。"),
        target && address && [
          ...branchActions(target),
          props.branchCompactionEnabled && h(BranchCompaction, {
            key: target.branch_id, api: props.api, scope: address, expectedHead: target.head_node_id,
            refreshVersion: refreshing.value, editable: canEdit && props.branchCompactionEditable,
            onSettled: refreshBranches,
          }),
          h(BranchHistory, {
            key: target.branch_id, api: props.api, scope: { ...agent, session_id: target.session_id }, branch: target,
            editable: props.contextEditable && !target.delivery?.archived,
            onForked: (created: ChainBranch) => {
              remember({ ...target, ...created }, true);
              void refreshBranches();
            },
          }),
          h("details", { key: target.session_id }, [
            h("summary", "查看对话历史"),
            h(SessionHistory, {
              ...agentProps(), key: target.branch_id, branchId: target.branch_id, session: {
                session_id: target.session_id, name: target.delivery?.name ?? target.sessionName,
                room: target.delivery && {
                  room_id: target.delivery.roomId, archived: target.delivery.archived,
                },
              },
            }),
          ]),
        ],
      ]);
      return slots.default?.({ configuration, sessions: body, usesBranch: !!configuration });
    };
  },
});
