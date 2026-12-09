import type { ObserverHost } from "@ghrah/observer-web/host";
import type { PropType } from "vue";
import { defineComponent, h, onMounted, onUnmounted, ref, shallowRef } from "vue";
import { BranchConfigurationEditor } from "./agent-branch-configuration.ts";
import { BranchCompaction } from "./agent-branch-compaction.ts";
import { ActionChainCanvas } from "./agent-action-chain-canvas.ts";
import type { ChainBranch, ChainNode, RoomBranchDelivery, SessionScope } from "./agent-manager-client.ts";
import { agentManagerApi, forkedBranch, nodeLabels } from "./agent-manager-client.ts";
import type { ManagementApi } from "./api.ts";
import { errorText, fieldValue, notice, submit, useCommands, usePage } from "./controls.ts";

const scopeProps = {
  api: { type: Object as PropType<ManagementApi>, required: true },
  scope: { type: Object as PropType<SessionScope>, required: true },
} as const;

const ChainNodeDetail = defineComponent({
  props: { ...scopeProps, nodeId: { type: String, required: true } },
  setup(props) {
    const result = shallowRef<ChainNode | null>(null);
    const error = ref("");
    const lifetime = new AbortController();
    const api = agentManagerApi(props.api);
    async function read() {
      error.value = "";
      try {
        const node = await api.node(props.scope, props.nodeId, lifetime.signal);
        if (!lifetime.signal.aborted) result.value = node;
      } catch {
        if (!lifetime.signal.aborted) error.value = "无法读取节点详情。";
      }
    }
    onMounted(read);
    onUnmounted(() => lifetime.abort());
    return () => {
      const node = result.value;
      const fields: [string, string | null][] = node ? [
        ["节点", node.node_id], ["父节点", node.parent_node_id], ["轮次", node.turn_id],
        ["运行实例", node.instance_id], ["调用编号", node.call_id], ["工具", node.tool_name],
        ["错误码", node.error_code], ["记录时间", node.recorded_at],
      ] : [];
      return h("section", { "aria-label": "节点详情", class: "agent-chain-detail" }, [
        h("h5", node ? nodeLabels[node.kind] ?? node.kind : "节点详情"),
        notice(error.value),
        error.value && h("button", { type: "button", onClick: read }, "重试读取节点"),
        !node && !error.value && h("p", "正在读取节点详情…"),
        node && h("dl", fields.flatMap(([label, value]) => value === null ? [] : [
          h("dt", { key: `${label}-label` }, label), h("dd", { key: `${label}-value` }, value),
        ])),
      ]);
    };
  },
});

const BranchHistory = defineComponent({
  props: {
    ...scopeProps,
    branch: { type: Object as PropType<ChainBranch>, required: true },
    editable: Boolean,
  },
  emits: { forked: (_branch: ChainBranch) => true },
  setup(props, { emit }) {
    const api = agentManagerApi(props.api);
    const create = useCommands(props.api, async () => {});
    const page = usePage((before, signal) => api.history(props.scope, props.branch.branch_id, before, signal));
    const selected = ref<string | null>(null);
    onMounted(() => { void page.read(); });
    return () => h("section", { "aria-label": "分支节点", "aria-busy": page.loading.value }, [
      notice(page.error.value),
      page.error.value && h("button", { type: "button", onClick: () => page.read() }, "重试读取节点"),
      page.loading.value && !page.data.value.items.length && h("p", { role: "status" }, "正在读取分支节点…"),
      !page.loading.value && !page.error.value && !page.data.value.items.length && h("p", "此分支暂无节点。"),
      page.data.value.items.length > 0 && h(ActionChainCanvas, {
        nodes: page.data.value.items, selected: selected.value,
        onSelect: (nodeId) => { selected.value = nodeId; },
      }),
      page.data.value.next !== null && h("button", {
        type: "button", disabled: page.loading.value, onClick: () => page.read(true),
      }, "加载更早节点"),
      selected.value && h(ChainNodeDetail, {
        key: selected.value, api: props.api, scope: props.scope, nodeId: selected.value,
      }),
      selected.value && props.editable && h("form", {
        class: "project-agent-session-controls",
        onSubmit: (event: Event) => {
          const node_id = selected.value;
          if (!node_id) return;
          submit(event, (data) => create.run("project-agent-chain-fork", {
            ...props.scope, branch_id: props.branch.branch_id, node_id, name: fieldValue(data, "name"),
          }, (value) => emit("forked", forkedBranch(value, props.scope, node_id)), true));
        },
      }, [
        h("label", ["分支名称", h("input", { name: "name", maxlength: 128, required: true })]),
        h("button", { type: "submit", disabled: create.busy.value }, "从选中节点创建分支"),
      ]),
      notice(create.error.value),
    ]);
  },
});

export const AgentActionChain = defineComponent({
  props: {
    ...scopeProps, editable: Boolean, configurationEnabled: Boolean, configurationEditable: Boolean,
    compactionEnabled: Boolean, compactionEditable: Boolean,
    host: { type: Object as PropType<ObserverHost>, required: true },
    roomId: String,
    roomDefaultBranchEditable: Boolean,
  },
  setup(props) {
    const api = agentManagerApi(props.api);
    const branches = shallowRef<ChainBranch[] | null>(null);
    const delivery = shallowRef<RoomBranchDelivery | null>(null);
    const branchId = ref("");
    const error = ref("");
    const reading = ref(false);
    const savingDefault = ref(false);
    const defaultIssue = ref("");
    const expanded = ref(false);
    const version = ref(0);
    const lifetime = new AbortController();
    onMounted(read);
    onUnmounted(() => lifetime.abort());

    async function read() {
      if (reading.value) return;
      reading.value = true;
      error.value = "";
      try {
        const loaded = await api.branches(props.scope, lifetime.signal);
        if (lifetime.signal.aborted) return;
        branches.value = loaded.items;
        delivery.value = loaded.delivery?.roomId === props.roomId ? loaded.delivery : null;
        version.value += 1;
      } catch {
        if (!lifetime.signal.aborted) error.value = "无法读取 ActionChain 分支。";
      } finally {
        reading.value = false;
      }
    }

    async function setRoomDefault(branch: ChainBranch, room: RoomBranchDelivery) {
      if (savingDefault.value || reading.value) return;
      const { project_id, agent_id } = props.scope;
      branchId.value = branch.branch_id;
      savingDefault.value = true;
      defaultIssue.value = "";
      try {
        await props.host.request("/api/project-room/default-branch", "POST", {
          body: { project_id, agent_id, room_id: room.roomId, branch_id: branch.branch_id, expected_revision: room.revision },
          signal: lifetime.signal,
        });
      } catch (error) {
        if (!lifetime.signal.aborted) {
          defaultIssue.value = errorText(error, "无法确认 Room 默认分支，请核对后重试。");
        }
      } finally {
        if (!lifetime.signal.aborted) await read();
        savingDefault.value = false;
      }
    }

    return () => {
      const list = branches.value ?? [];
      const room = delivery.value;
      const defaultBranch = room?.defaultBranchId
        ? list.find((item) => item.branch_id === room.defaultBranchId)
        : list.find((item) => item.name === "main");
      const branch = list.find((item) => item.branch_id === branchId.value) ?? defaultBranch ?? list[0];
      return [
        h("section", { "aria-label": "会话与分支", "aria-busy": reading.value }, [
          h("div", { class: "project-agent-session-controls" }, [
            branch && h("label", ["分支", h("select", {
              value: branch.branch_id,
              onChange: (event: Event) => { branchId.value = (event.currentTarget as HTMLSelectElement).value; },
            }, list.map((item) => h("option", { value: item.branch_id, key: item.branch_id }, item.name)))]),
            room && defaultBranch && h("span", { role: "status" }, "Room 默认分支 · " + defaultBranch.name),
            branch && room?.active && props.roomDefaultBranchEditable && h("button", {
              type: "button", disabled: savingDefault.value || reading.value || !!error.value ||
                branch.branch_id === defaultBranch?.branch_id,
              onClick: () => setRoomDefault(branch, room),
            }, "设为 Room 默认分支"),
            (error.value || !branch && !reading.value) &&
              h("button", { type: "button", disabled: reading.value || savingDefault.value, onClick: read }, "刷新分支"),
          ]),
          notice(error.value),
          notice(defaultIssue.value),
          reading.value && !branch && h("p", { role: "status" }, "正在读取分支…"),
          branches.value?.length === 0 && h("p", "此会话尚无已记录的执行链。"),
        ]),
        h("details", {
          class: "agent-chain", onToggle: (event: Event) => {
            expanded.value = (event.currentTarget as HTMLDetailsElement).open;
          },
        }, [
          h("summary", "ActionChain"),
          expanded.value && h("section", { "aria-label": "ActionChain", "aria-busy": reading.value }, [
            h("div", { class: "project-agent-session-controls" }, [
              h("button", { type: "button", disabled: reading.value || savingDefault.value, onClick: read }, "刷新 ActionChain"),
            ]),
            branch && props.configurationEnabled && h(BranchConfigurationEditor, {
              key: branch.branch_id, api: props.api, scope: props.scope, branchId: branch.branch_id,
              editable: props.configurationEditable,
              onSaved: () => { void read(); },
            }),
            branch && props.compactionEnabled && h(BranchCompaction, {
              key: branch.branch_id, api: props.api, scope: { ...props.scope, branch_id: branch.branch_id },
              expectedHead: branch.head_node_id, refreshVersion: version.value, editable: props.compactionEditable,
              onSettled: () => { void read(); },
            }),
            branch && h(BranchHistory, {
              key: `${branch.branch_id}:${version.value}`, api: props.api, scope: props.scope, branch, editable: props.editable,
              onForked: (created) => {
                branches.value = [...(branches.value ?? []).filter((item) => item.branch_id !== created.branch_id), created];
                branchId.value = created.branch_id;
              },
            }),
          ]),
        ]),
      ];
    };
  },
});
