import type { ObserverHost } from "@ghrah/observer-web/host";
import type { PropType, SlotsType, VNodeChild } from "vue";
import { computed, defineComponent, h, onMounted, onUnmounted, ref, shallowRef, watch } from "vue";
import { BranchHistory } from "./agent-action-chain.ts";
import { BranchCompaction } from "./agent-branch-compaction.ts";
import { BranchConfigurationEditor } from "./agent-branch-configuration.ts";
import { agentManagerApi, createdContext } from "./agent-manager-client.ts";
import type { ChainBranch, CompactionReceipt, RoomBranchDelivery } from "./agent-manager-client.ts";
import { ContextCompaction } from "./agent-context-compaction.ts";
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
  selector: VNodeChild;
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
    modelNames: { type: Array as PropType<string[] | null>, default: null },
    refreshVersion: { type: Number, required: true },
    idleInstanceId: { type: String as PropType<string | null>, default: null },
  },
  slots: Object as SlotsType<{ default: AgentSessionSections }>,
  setup(props, { slots }) {
    const selected = shallowRef<AgentSession>();
    const directory = usePage((cursor, signal) => props.api.agentSessions(props.projectId, props.agentId, cursor, signal));
    const created = ref<AgentSession[]>([]);
    const items = computed(() => {
      const available = new Map(directory.data.value.items.map((item) => [item.session_id, item]));
      for (const item of created.value) {
        if (!available.has(item.session_id)) available.set(item.session_id, item);
      }
      const retained = selected.value;
      if (retained && !available.has(retained.session_id)) available.set(retained.session_id, retained);
      return [...available.values()];
    });
    const session = computed(() => items.value.find((item) => item.session_id === selected.value?.session_id));
    const scope = computed(() => session.value && {
      project_id: props.projectId, agent_id: props.agentId, session_id: session.value.session_id,
    });

    const api = agentManagerApi(props.api);
    const delivery = shallowRef<RoomBranchDelivery | null>(null);
    const branches = usePage<ChainBranch>(async (_cursor, signal) => {
      const result = scope.value && await api.branches(scope.value, signal);
      if (!signal.aborted) delivery.value = result?.delivery ?? null;
      return { items: result?.items ?? [], next: null, revision: null };
    });
    const branchId = ref("");
    const chainVersion = ref(0);
    const defaultBranch = computed(() => {
      const list = branches.data.value.items;
      const id = delivery.value?.defaultBranchId;
      return id ? list.find((item) => item.branch_id === id) : list.find((item) => item.name === "main");
    });
    const branch = computed(() => {
      const list = branches.data.value.items;
      return list.find((item) => item.branch_id === branchId.value) ?? defaultBranch.value ?? list[0];
    });
    const savingDefault = ref(false);
    const defaultIssue = ref("");
    const lifetime = new AbortController();

    onMounted(() => { void directory.read(); });
    onUnmounted(() => lifetime.abort());
    watch(() => scope.value?.session_id, () => {
      branchId.value = "";
      delivery.value = null;
      defaultIssue.value = "";
      branches.data.value = { items: [], next: null, revision: null };
      if (props.actionChainEnabled) void branches.read();
    });
    watch(() => props.refreshVersion, () => {
      void directory.read();
      if (props.actionChainEnabled && scope.value) void refreshChain();
    });

    async function refreshChain() {
      const sessionId = selected.value?.session_id;
      await branches.read();
      if (selected.value?.session_id === sessionId && !branches.error.value) chainVersion.value += 1;
    }

    async function setRoomDefault(target: ChainBranch, room: RoomBranchDelivery) {
      if (savingDefault.value || session.value?.session_id !== target.session_id
          || session.value.room?.room_id !== room.roomId) return;
      branchId.value = target.branch_id;
      savingDefault.value = true;
      defaultIssue.value = "";
      try {
        await props.host.request("/api/project-room/default-branch", "POST", {
          body: { project_id: props.projectId, room_id: room.roomId, agent_id: props.agentId,
            branch_id: target.branch_id, expected_revision: room.revision },
          signal: lifetime.signal,
        });
      } catch (error) {
        if (!lifetime.signal.aborted && session.value?.session_id === target.session_id) {
          defaultIssue.value = errorText(error, "无法确认 Room 默认分支，请核对后重试。");
        }
      } finally {
        if (!lifetime.signal.aborted && session.value?.session_id === target.session_id) await refreshChain();
        savingDefault.value = false;
      }
    }

    function updateHead(target: ChainBranch, head: string) {
      if (selected.value?.session_id !== target.session_id) return;
      const page = branches.data.value;
      const latest = page.items.find((item) => item.branch_id === target.branch_id);
      if (latest && latest.head_node_id !== head) {
        branches.data.value = {
          ...page, items: page.items.map((item) => item === latest ? { ...item, head_node_id: head } : item),
        };
      }
    }

    const receipts = new Map<string, CompactionReceipt>();
    const create = useCommands(props.api, () => directory.read());
    const pendingName = ref("");

    return () => {
      const { next } = directory.data.value;
      const executing = items.value.find((item) => item.session_id === props.executingSessionId);
      const current = session.value;
      const address = scope.value;
      const target = branch.value;
      const room = delivery.value;
      const contextEditable = props.contextEditable && !current?.room?.archived;
      const usesBranch = props.branchConfigurationEnabled && !!current;
      const branchPicker = address && props.actionChainEnabled && h("div", { class: "project-agent-session-controls" }, [
        target && h("label", ["分支", h("select", {
          value: target.branch_id,
          onChange: (event: Event) => { branchId.value = (event.currentTarget as HTMLSelectElement).value; },
        }, branches.data.value.items.map((item) => h("option", { value: item.branch_id, key: item.branch_id }, item.name)))]),
        room && defaultBranch.value && h("span", { role: "status" }, "Room 默认分支 · " + defaultBranch.value.name),
        target && room?.active && props.roomDefaultBranchEditable &&
          h("button", {
            type: "button",
            disabled: savingDefault.value || branches.loading.value || !!branches.error.value ||
              target.branch_id === defaultBranch.value?.branch_id,
            onClick: () => setRoomDefault(target, room),
          }, "设为 Room 默认分支"),
        notice(defaultIssue.value),
        notice(branches.error.value),
        branches.loading.value && !target && h("p", { role: "status" }, "正在读取分支…"),
        !branches.loading.value && !branches.error.value && !target && h("p", "此会话尚无已记录的执行链。"),
        !target && h("button", { type: "button", disabled: branches.loading.value, onClick: refreshChain }, "刷新分支"),
      ]);
      const selector = h("div", { class: "project-agent-session-controls" }, [
        items.value.length > 0 && h("label", [props.branchConfigurationEnabled ? "配置范围" : "查看会话", h("select", {
          value: current?.session_id ?? "",
          onChange: (event: Event) => {
            const id = (event.currentTarget as HTMLSelectElement).value;
            selected.value = items.value.find((item) => item.session_id === id);
          },
        }, [h("option", { value: "" }, props.branchConfigurationEnabled ? "新分支默认配置" : "请选择会话"),
          ...items.value.map((entry) => h("option", {
            key: entry.session_id, value: entry.session_id,
          }, sessionLabel(entry)))])]),
        next !== null && h("button", {
          type: "button", disabled: directory.loading.value, onClick: () => directory.read(true),
        }, "加载更多会话"),
        props.branchConfigurationEnabled && branchPicker,
      ]);
      const configuration = usesBranch && target && address && h(BranchConfigurationEditor, {
        key: `${address.session_id}:${target.branch_id}`,
        api: props.api, scope: address, branchId: target.branch_id, expectedHead: target.head_node_id,
        modelNames: props.modelNames, editable: props.branchConfigurationEditable && !current.room?.archived,
        onObserved: (head) => updateHead(target, head),
      });
      const sessions = h("section", {
        class: "project-agent-block project-agent-sessions", "aria-label": "Session 浏览", "aria-busy": directory.loading.value,
      }, [
        h("h4", "Session 会话"),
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
            selected.value = session;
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
        directory.loading.value && !items.value.length && h("p", "正在读取会话目录…"),
        !directory.loading.value && !directory.error.value && !items.value.length && next === null && h("p", "暂无可查看的会话。"),
        !props.branchConfigurationEnabled && selector,
        current && address && h("section", { key: current.session_id, class: "project-agent-stack", "aria-label": "Session 详情" }, [
          h(SessionHistory, {
            host: props.host, api: props.api, projectId: props.projectId, agentId: props.agentId, session: current,
          }),
          (!props.branchCompactionEditable && contextEditable || receipts.has(current.session_id)) && h(ContextCompaction, {
            api: props.api, scope: address, instanceId: contextEditable ? props.idleInstanceId : null,
            initialReceipt: receipts.get(current.session_id),
            onReceipt: (receipt) => { receipts.set(current.session_id, receipt); },
          }),
          props.actionChainEnabled && h("section", { class: "agent-chain project-agent-stack", "aria-label": "ActionChain" }, [
            h("div", { class: "project-agent-session-controls" }, [
              h("h5", "ActionChain"),
              target && h("button", { type: "button", disabled: branches.loading.value, onClick: refreshChain }, "刷新 ActionChain"),
            ]),
            !props.branchConfigurationEnabled && branchPicker,
            target && props.branchCompactionEnabled && h(BranchCompaction, {
              key: target.branch_id, api: props.api, scope: { ...address, branch_id: target.branch_id },
              expectedHead: target.head_node_id, refreshVersion: chainVersion.value,
              editable: props.branchCompactionEditable && !current.room?.archived,
              onSettled: refreshChain,
            }),
            target && h(BranchHistory, {
              key: `${target.branch_id}:${target.head_node_id}`,
              api: props.api, scope: address, branch: target, editable: contextEditable,
              onForked: (created) => {
                const page = branches.data.value;
                branches.data.value = { ...page, items: [...page.items.filter((item) => item.branch_id !== created.branch_id), created] };
                branchId.value = created.branch_id;
              },
            }),
          ]),
        ]),
      ]);
      return slots.default?.({ selector: props.branchConfigurationEnabled && selector, configuration, sessions, usesBranch });
    };
  },
});
