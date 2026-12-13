import type { ObserverHost } from "@ghrah/observer-web/host";
import type { PropType, SlotsType, VNodeChild } from "vue";
import { computed, defineComponent, h, onMounted, onUnmounted, ref, shallowRef, watch } from "vue";
import { timeLabel } from "./agent-chain-turn.ts";
import { TurnControls } from "./room/turn-controls.ts";
import { actionChainCanvasStyles } from "./agent-action-chain-styles.ts";
import { BranchHistory } from "./agent-action-chain.ts";
import { BranchCompaction } from "./agent-branch-compaction.ts";
import { BranchConfigurationEditor } from "./agent-branch-configuration.ts";
import { agentManagerApi, branchRecord } from "./agent-manager-client.ts";
import type { BranchOrder, BranchScope, ChainBranch, ChainTopology, DirectoryBranch } from "./agent-manager-client.ts";
import type { ManagementApi } from "./api.ts";
import { errorText, fieldValue, notice, submit, useCommands, usePage } from "./controls.ts";
import { AttachmentView } from "./room/attachment-view.ts";
import type { TurnControlTarget, TurnData } from "./room/turn-data.ts";
import { deliveryLabel, turnStateLabels } from "./room/turn-data.ts";

const branchProps = {
  host: { type: Object as PropType<ObserverHost>, required: true },
  api: { type: Object as PropType<ManagementApi>, required: true },
  projectId: { type: String, required: true },
  agentId: { type: String, required: true },
} as const;

export interface AgentBranchSections {
  configuration: VNodeChild;
  chain: VNodeChild;
  create: VNodeChild;
  usesBranch: boolean;
}

function turnRow(turn: TurnData, host: ObserverHost, projectId: string, roomId?: string) {
  const at = turn.submitted_at ? new Date(turn.submitted_at) : null;
  const scope = roomId ? { projectId, roomId } : null;
  return h("li", { key: turn.delivery_id, class: "project-agent-session-turn" }, [
    h("div", { class: "project-agent-session-meta" }, [
      h("strong", deliveryLabel(turn)),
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

const BranchTranscript = defineComponent({
  props: {
    ...branchProps,
    branchScope: { type: Object as PropType<BranchScope>, required: true },
    branchLabel: { type: String, required: true },
  },
  setup(props) {
    const api = agentManagerApi(props.api);
    const history = usePage((before, signal) => api.transcript(props.branchScope, before, signal));
    onMounted(() => { void history.read(); });
    return () => h("section", {
      class: "project-agent-session-history", "aria-label": "分支对话", "aria-busy": history.loading.value,
    }, [
      h("div", { class: "project-agent-session-controls" }, [
        h("h5", `正在查看 ${props.branchLabel}`),
        h("button", { type: "button", disabled: history.loading.value, onClick: () => history.read() }, "刷新历史"),
      ]),
      notice(history.error.value),
      history.loading.value && !history.data.value.items.length && h("p", { role: "status" }, "正在读取分支对话…"),
      !history.loading.value && !history.error.value && !history.data.value.items.length && h("p", "此分支暂无轮次。"),
      history.data.value.items.length > 0 && h("ol", { "aria-label": "对话轮次" }, history.data.value.items.map(
        (turn) => turnRow(turn, props.host, props.projectId, props.branchScope.room_id),
      )),
      history.data.value.next !== null && h("button", {
        type: "button", disabled: history.loading.value, onClick: () => history.read(true),
      }, "加载更早轮次"),
    ]);
  },
});

export const AgentBranches = defineComponent({
  props: {
    ...branchProps,
    executingBranchId: { type: String as PropType<string | null>, default: null },
    executionKnown: { type: Boolean, required: true },
    actionChainEnabled: Boolean,
    contextEditable: Boolean,
    forkEditable: Boolean,
    roomDefaultBranchEditable: Boolean,
    branchUpdateEnabled: Boolean,
    branchConfigurationEnabled: Boolean,
    branchConfigurationEditable: Boolean,
    branchCompactionEnabled: Boolean,
    branchCompactionEditable: Boolean,
    modelNames: { type: Array as PropType<string[] | null>, default: null },
    refreshVersion: { type: Number, required: true },
    turns: Array as PropType<TurnControlTarget[]>,
    controlEnabled: Boolean,
    abortOnly: Boolean,
    refreshAgent: Function as PropType<() => Promise<void>>,
  },
  slots: Object as SlotsType<{ default: AgentBranchSections }>,
  setup(props, { slots }) {
    const agent = { project_id: props.projectId, agent_id: props.agentId };
    const api = agentManagerApi(props.api);
    const order = ref<BranchOrder>("activity");
    const branches = usePage((cursor, signal) => api.branchDirectory(agent, cursor, signal,
      props.actionChainEnabled ? order.value : undefined));
    const visible = shallowRef<Set<string> | null>(null);
    const graph = shallowRef<ChainTopology | null>(null);
    const graphError = ref("");
    const graphBusy = ref(false);
    let graphRequest: AbortController | undefined;
    const requestedNode = ref<string | null>(null);
    const onlyCurrent = ref(false);
    const controlId = ref("");
    const activeKey = computed(() => (props.turns ?? []).map(
      (turn) => [turn.turn_id, turn.state, turn.generation].join("/")).join(","));
    const controlTurn = computed(() => {
      const turns = props.turns ?? [];
      const explicit = turns.find((turn) => turn.turn_id === controlId.value);
      if (explicit) return explicit;
      return turns.length === 1 && turns[0]?.branch_id === branch.value?.branch_id ? turns[0] : undefined;
    });
    const selectedBranch = ref("");
    const retained = shallowRef<DirectoryBranch>();
    const lifetime = new AbortController();
    const routeError = ref("");
    const savingDefault = ref(false);
    const defaultRoomId = ref("");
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
        ?? list.find((item) => !item.archived && item.is_main)
        ?? list.find((item) => !item.archived) ?? list[0];
    });
    const scope = computed(() => branch.value && {
      ...agent, branch_id: branch.value.branch_id,
    });

    const graphBranches = computed(() => {
      const list = branchItems.value;
      if (onlyCurrent.value) return branch.value ? [branch.value] : [];
      if (visible.value !== null) return list.filter((item) => visible.value?.has(item.branch_id));
      const first = list.slice(0, 4);
      return branch.value && !first.includes(branch.value) ? [...first.slice(0, 3), branch.value] : first;
    });
    const graphKey = computed(() => JSON.stringify(graphBranches.value.map(
      (item) => [item.branch_id, item.head_node_id])));
    const graphNames = computed(() => Object.fromEntries(
      graphBranches.value.map((item) => [item.branch_id, branchLabel(item)])));

    async function readTopology() {
      graphRequest?.abort();
      const request = new AbortController();
      graphRequest = request;
      const selected = graphBranches.value;
      graphError.value = "";
      if (!props.actionChainEnabled || !selected.length) {
        graph.value = null;
        graphBusy.value = false;
        return;
      }
      graphBusy.value = true;
      try {
        const result = await api.topology(agent, selected, request.signal);
        if (!request.signal.aborted) graph.value = result;
      } catch (error) {
        if (!request.signal.aborted) graphError.value = errorText(error, "无法读取多分支轨迹。");
      } finally {
        if (!request.signal.aborted) graphBusy.value = false;
      }
    }

    function showBranch(item: DirectoryBranch, checked: boolean) {
      const next = new Set(graphBranches.value.map((row) => row.branch_id));
      onlyCurrent.value = false;
      if (checked && next.size < 6) next.add(item.branch_id);
      if (!checked) next.delete(item.branch_id);
      visible.value = next;
    }

    function switchToNode(branchId: string, nodeId: string) {
      requestedNode.value = nodeId;
      selectedBranch.value = branchId;
    }

    function roomDefault(item: DirectoryBranch): boolean {
      return item.rooms.some((room) => room.defaultBranchId === item.branch_id);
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
          const current = await api.branch(agent, previous.branch_id, controller.signal);
          if (controller.signal.aborted || branch.value?.branch_id !== previous.branch_id) return;
          if (current) remember(current);
          else retained.value = undefined;
        } catch (error) {
          if (!controller.signal.aborted) routeError.value = errorText(error, "无法刷新当前分支。");
        }
      }
      if (!controller.signal.aborted) refreshing.value += 1;
    }

    const commands = useCommands(props.api, refreshBranches);
    onMounted(() => { void branches.read(); });
    watch(graphKey, () => { void readTopology(); }, { immediate: true });
    watch(order, () => { void refreshBranches(); });
    onUnmounted(() => { lifetime.abort(); refreshController?.abort(); graphRequest?.abort(); });
    watch(() => [props.refreshVersion, activeKey.value], () => {
      void refreshBranches();
    });
    watch(() => branch.value?.branch_id, () => {
      renaming.value = false;
      archiving.value = false;
      routeError.value = "";
      controlId.value = "";
    });

    async function setRoomDefault(target: DirectoryBranch) {
      const room = selectedRoom(target);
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

    function selectedRoom(item: DirectoryBranch) {
      const options = item.rooms.filter((room) => room.active);
      return options.find((room) => room.roomId === defaultRoomId.value)
        ?? options.find((room) => room.defaultBranchId === item.branch_id)
        ?? options[0];
    }

    function branchLabel(item: DirectoryBranch) {
      return [item.name, item.archived ? "已归档" : null].filter(Boolean).join(" · ");
    }

    function picker(target?: DirectoryBranch) {
      return branchItems.value.length > 0 && h("label", ["分支", h("select", {
        value: target?.branch_id ?? "",
        onChange: (event: Event) => {
          requestedNode.value = null;
          selectedBranch.value = (event.target as HTMLSelectElement).value;
        },
      }, branchItems.value.map((item) =>
        h("option", { value: item.branch_id, key: item.branch_id }, branchLabel(item))))]);
    }

    function transcript(target: DirectoryBranch, address: BranchScope) {
      return h(BranchTranscript, {
        ...agentProps(), key: target.branch_id, branchScope: address,
        branchLabel: target.name,
      });
    }

    function readOnlyBranches() {
      const target = branch.value;
      const address = scope.value;
      return h("section", { class: "project-agent-block", "aria-label": "分支浏览" }, [
        h("h4", "分支对话"),
        picker(target),
        notice(branches.error.value),
        branches.error.value && h("button", { type: "button", onClick: () => branches.read() }, "重新读取分支目录"),
        branches.data.value.next !== null && h("button", { type: "button", disabled: branches.loading.value,
          onClick: () => branches.read(true) }, "加载更多分支"),
        target && address && transcript(target, address),
      ]);
    }

    function agentProps() {
      return { host: props.host, api: props.api, projectId: props.projectId, agentId: props.agentId };
    }

    function branchActions(target: DirectoryBranch) {
      const address = { ...agent, branch_id: target.branch_id };
      const canUpdate = props.branchUpdateEnabled && !target.archived;
      const currentDefault = roomDefault(target);
      const activeRooms = target.rooms.filter((room) => room.active);
      const room = selectedRoom(target);
      return [
        h("div", { class: "project-agent-session-controls" }, [
          props.roomDefaultBranchEditable && !target.archived && activeRooms.length > 1 &&
            h("label", ["设置默认分支的 Room", h("select", {
              value: room?.roomId ?? "",
              onChange: (event: Event) => { defaultRoomId.value = (event.target as HTMLSelectElement).value; },
            }, activeRooms.map((entry) => h("option", { key: entry.roomId, value: entry.roomId }, entry.name)))]),
          room && h("span", { role: "status" }, "Room 默认分支 · " +
            (branchItems.value.find((row) => row.branch_id === room.defaultBranchId)?.name ?? "请加载对应分支")),
          room && props.roomDefaultBranchEditable && !target.archived &&
            h("button", {
              type: "button",
              disabled: savingDefault.value || room.defaultBranchId === target.branch_id || branches.loading.value,
              onClick: () => setRoomDefault(target),
            }, "设为 Room 默认分支"),
          canUpdate && h("details", { class: "ac-branch-menu" }, [
            h("summary", "分支操作"),
            h("button", { type: "button", disabled: commands.busy.value,
              onClick: () => { renaming.value = !renaming.value; archiving.value = false; } }, "重命名分支"),
            h("button", { type: "button", disabled: commands.busy.value || currentDefault,
              onClick: () => { archiving.value = !archiving.value; renaming.value = false; } }, "归档分支"),
          ]),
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
        configuration: null, chain: readOnlyBranches(), create: null, usesBranch: false,
      });
      const target = branch.value;
      const address = scope.value;
      const canEdit = !!target && !target.archived;
      const configuration = props.branchConfigurationEnabled && target && address && h(BranchConfigurationEditor, {
        key: target.branch_id, api: props.api, scope: address, branchId: target.branch_id,
        expectedHead: target.head_node_id, modelNames: props.modelNames,
        editable: canEdit && props.branchConfigurationEditable,
        onObserved: (head) => { if (head !== target.head_node_id) remember({ ...target, head_node_id: head }); },
      });
      const createButton = props.contextEditable && h("button", { type: "button", "aria-expanded": creating.value,
        onClick: () => { creating.value = !creating.value; } }, "新建分支");
      const active = props.turns?.filter((turn) => turn.branch_id === target?.branch_id) ?? [];
      const body = h("section", { class: "project-agent-block agent-chain project-agent-stack", "aria-label": "ActionChain" }, [
        h("style", actionChainCanvasStyles),
        h("header", { class: "ac-toolbar" }, [
          h("h4", "ActionChain"),
          h("span", { class: "ac-muted", role: "status" }, !props.executionKnown ? "当前执行范围未知" :
            props.executingBranchId
              ? "当前有轮次正在执行"
              : "当前没有执行中的轮次。"),
          h("button", { type: "button", disabled: branches.loading.value, onClick: refreshBranches }, "刷新 ActionChain"),
        ]),
        h("div", { class: "ac-toolbar ac-branch-toolbar", "aria-label": "分支工具栏" }, [
          picker(target),
          target && h("span", { class: "project-status-chip" }, target.archived ? "已归档" :
            active.length ? turnStateLabels[active[0]!.state] : "可浏览"),
          target && h("span", { class: "ac-muted" }, "最近活动 " + timeLabel(target.activityAt)),
          props.controlEnabled && props.turns && props.turns.length > 0 && h("label", ["可控轮次",
            h("select", { value: controlTurn.value?.turn_id ?? "", onChange: (event: Event) => {
              controlId.value = (event.target as HTMLSelectElement).value;
            } }, [
              h("option", { value: "" }, "请选择轮次"),
              ...props.turns.map((turn) => h("option", { key: turn.turn_id, value: turn.turn_id },
                (branchItems.value.find((entry) => entry.branch_id === turn.branch_id)?.name ?? turn.branch_id)
                + " · " + turnStateLabels[turn.state])),
            ]),
          ]),
          props.controlEnabled && controlTurn.value && h("ul", { class: "ac-control-turn",
            "aria-label": "活动与挂起轮次" }, [h("li", { key: controlTurn.value.turn_id }, [
              h("span", turnStateLabels[controlTurn.value.state] + " · " +
                (branchItems.value.find((entry) => entry.branch_id === controlTurn.value?.branch_id)?.name ?? "其他分支")),
              h(TurnControls, { api: props.api, projectId: props.projectId, target: controlTurn.value,
                surface: "management", abortOnly: props.abortOnly,
                refresh: async () => { await props.refreshAgent?.(); await refreshBranches(); },
              }),
            ])]),
        ]),
        creating.value && props.contextEditable && h("form", { class: "project-agent-session-controls",
          onSubmit: (event: Event) => submit(event, (data) => commands.run("project-agent-branch-create", {
            ...agent, name: fieldValue(data, "name"),
          }, (value) => {
            const created = branchRecord(value);
            requestedNode.value = null;
            remember({ ...created, rooms: target?.rooms ?? [] }, true);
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
          h("details", { class: "ac-visible" }, [
            h("summary", `轨迹分支 · ${graphBranches.value.length} 条`),
            h("label", ["排序依据", h("select", { value: order.value, onChange: (event: Event) => {
              order.value = (event.target as HTMLSelectElement).value as BranchOrder;
            } }, [
              h("option", { value: "activity" }, "最后新增节点"),
              h("option", { value: "message" }, "最后收到消息"),
            ])]),
            h("button", { type: "button", "aria-pressed": onlyCurrent.value, onClick: () => {
              onlyCurrent.value = !onlyCurrent.value;
            } }, "只显示正在浏览的分支"),
            h("fieldset", [
              h("legend", "可见分支（最多 6 条）"),
              ...branchItems.value.map((item) => {
                const checked = graphBranches.value.some((row) => row.branch_id === item.branch_id);
                return h("label", { key: item.branch_id }, [
                  h("input", { type: "checkbox", checked, disabled: !checked && graphBranches.value.length >= 6,
                    onChange: (event: Event) => showBranch(item, (event.target as HTMLInputElement).checked) }),
                  branchLabel(item), h("span", { class: "ac-muted" }, timeLabel(
                    order.value === "activity" ? item.activityAt : item.receivedAt)),
                ]);
              }),
            ]),
            branches.data.value.next !== null && h("button", { type: "button", disabled: branches.loading.value,
              onClick: () => branches.read(true) }, "加载更多分支"),
          ]),
          notice(graphError.value),
          graphError.value && h("button", { type: "button", disabled: graphBusy.value,
            onClick: readTopology }, "重试读取多分支轨迹"),
          h(BranchHistory, {
            key: target.branch_id, api: props.api, host: props.host, scope: address, branch: target,
            topology: graph.value, hideTrace: !onlyCurrent.value && visible.value?.size === 0, branchNames: graphNames.value,
            refreshVersion: refreshing.value, initialNodeId: requestedNode.value ?? undefined,
            onBrowseNode: switchToNode,
            editable: props.forkEditable,
            onForked: (created: ChainBranch) => {
              requestedNode.value = null;
              remember({ ...target, ...created }, true);
              void refreshBranches();
            },
          }),
          h("details", { key: target.branch_id }, [
            h("summary", "查看对话历史"),
            transcript(target, address),
          ]),
        ],
      ]);
      return slots.default?.({ configuration, chain: body, create: createButton, usesBranch: !!configuration });
    };
  },
});
