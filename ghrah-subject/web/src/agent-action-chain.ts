import type { ObserverHost } from "@ghrah/observer-web/host";
import type { PropType } from "vue";
import { computed, defineComponent, h, onMounted, onUnmounted, ref, shallowRef, watch } from "vue";
import { ActionChainCanvas } from "./agent-action-chain-canvas.ts";
import type { BranchRoomScope, BranchUsage, ChainBranch, ChainNode, ChainTopology } from "./agent-manager-client.ts";
import { agentManagerApi, chainNodeLabel, forkedBranch, nodeLabels } from "./agent-manager-client.ts";
import { renderUsage } from "./agent-branch-compaction.ts";
import type { ManagementApi } from "./api.ts";
import { ChainTurnDetail, elapsed, timeLabel } from "./agent-chain-turn.ts";
import { deliveryLabel, type TurnData } from "./room/turn-data.ts";
import { fieldValue, notice, submit, useCommands, usePage } from "./controls.ts";

const scopeProps = {
  api: { type: Object as PropType<ManagementApi>, required: true },
  scope: { type: Object as PropType<BranchRoomScope>, required: true },
} as const;

const modelFailures: Readonly<Record<string, string>> = {
  MODEL_INCOMPLETE: "模型响应在完成前结束。这次响应中的工具调用未执行。",
  INVALID_MODEL_OUTPUT: "收到了模型响应，但文字或工具调用未通过解析。这次响应中的工具调用未执行。",
  MODEL_TIMEOUT: "等待模型响应超时。",
  MODEL_UNAVAILABLE: "无法取得可用的模型响应。",
  REPLY_TOO_LARGE: "模型响应超过可接收的大小。",
};

function nodeOutcome(node: ChainNode): string {
  if (node.error_code && Object.hasOwn(modelFailures, node.error_code)) {
    return modelFailures[node.error_code]!;
  }
  switch (node.kind) {
    case "model_replied":
      if (node.error_code) return "这一模型步骤失败，轮次未采用这次响应。";
      return node.model_text === "" ? "模型已返回，可见文字为空。" : "";
    case "tool_returned":
      return `${node.tool_name ?? "工具"}${node.error_code ? "返回了错误。" : "已返回结果。"}`;
    default:
      return "";
  }
}

const ChainNodeDetail = defineComponent({
  props: {
    ...scopeProps,
    nodeId: { type: String, required: true },
    branchId: { type: String, required: true },
    headId: String,
    turnLabel: String,
  },
  emits: { loaded: (_node: ChainNode) => true },
  setup(props, { emit }) {
    const result = shallowRef<ChainNode | null>(null);
    const error = ref("");
    const log = ref("");
    const logNext = ref<number | null>(null);
    const readingLog = ref(false);
    let logRequest: AbortController | undefined;
    let request: AbortController | undefined;
    const api = agentManagerApi(props.api);
    async function read() {
      request?.abort();
      const current = new AbortController();
      request = current;
      error.value = "";
      try {
        const node = await api.node({ ...props.scope, branch_id: props.branchId }, props.nodeId, current.signal);
        if (!current.signal.aborted) {
          if (result.value?.node_id !== node.node_id || !log.value) {
            log.value = node.failureLog?.text ?? "";
            logNext.value = node.failureLog?.next ?? null;
          }
          result.value = node;
          emit("loaded", node);
        }
      } catch {
        if (!current.signal.aborted) error.value = "无法读取节点详情。";
      }
    }
    async function readLog() {
      if (logNext.value === null || readingLog.value) return;
      const current = new AbortController();
      logRequest = current;
      readingLog.value = true;
      error.value = "";
      try {
        const node = await api.node({ ...props.scope, branch_id: props.branchId }, props.nodeId,
          current.signal, logNext.value);
        if (!current.signal.aborted && node.failureLog) {
          log.value += node.failureLog.text;
          logNext.value = node.failureLog.next;
        }
      } catch {
        if (!current.signal.aborted) error.value = "无法读取下一段异常日志。";
      } finally {
        if (!current.signal.aborted) readingLog.value = false;
      }
    }
    onMounted(read);
    watch(() => props.headId, read);
    onUnmounted(() => { request?.abort(); logRequest?.abort(); });
    return () => {
      const node = result.value;
      const outcome = node && nodeOutcome(node);
      const fields: [string, string | null][] = node ? [
        ["节点", node.node_id], ["父节点", node.parent_node_id], ["轮次", node.turn_id],
        ["运行实例", node.instance_id], ["调用编号", node.call_id], ["工具", node.tool_name],
        ["错误码", node.error_code], ["记录时间", node.recorded_at],
      ] : [];
      return h("section", { "aria-label": "节点详情", class: "agent-chain-detail" }, [
        h("h5", node ? chainNodeLabel(node) : "节点详情"),
        notice(error.value),
        error.value && h("button", { type: "button", onClick: read }, "重试读取节点"),
        !node && !error.value && h("p", "正在读取节点详情…"),
        node && h("p", { class: "ac-muted" }, [
          node.recorded_at && h("time", { datetime: node.recorded_at }, timeLabel(node.recorded_at)),
          node.turn_id && " · " + (props.turnLabel ?? "所选轮次"),
        ]),
        outcome && h("p", outcome),
        node?.failureLog && h("section", { class: "ac-failure", "aria-label": "异常日志" }, [
          h("h6", "异常日志"),
          !node.failureLog.captured && h("p", "当前记录包含结算原因。执行实例没有留下可读取的异常堆栈。"),
          h("pre", log.value || "暂无可读日志"),
          logNext.value !== null && h("button", { type: "button", disabled: readingLog.value,
            onClick: readLog }, "加载下一段日志"),
        ]),
        node?.settlement && h("p", nodeLabels[node.settlement]),
        node?.model_text && h("p", { class: "project-agent-session-text" }, node.model_text),
        node?.fork_reason && h("p", node.fork_reason),
        node && h("details", [
          h("summary", "诊断详情"),
          h("dl", fields.flatMap(([label, value]) => value === null ? [] : [
            h("dt", { key: `${label}-label` }, label), h("dd", { key: `${label}-value` }, value),
          ])),
          renderUsage("轮次可见", node.turn_usage),
        ]),
      ]);
    };
  },
});

export const BranchHistory = defineComponent({
  props: {
    ...scopeProps,
    host: { type: Object as PropType<ObserverHost>, required: true },
    branch: { type: Object as PropType<ChainBranch>, required: true },
    topology: Object as PropType<ChainTopology | null>,
    hideTrace: Boolean,
    branchNames: Object as PropType<Readonly<Record<string, string>>>,
    roomName: String,
    refreshVersion: Number,
    initialNodeId: String,
    editable: Boolean,
  },
  emits: { forked: (_branch: ChainBranch) => true, browseNode: (_branch: string, _node: string) => true },
  setup(props, { emit }) {
    const api = agentManagerApi(props.api);
    const create = useCommands(props.api, async () => {});
    const usage = shallowRef<BranchUsage | null>(null);
    const page = usePage(async (before, signal) => {
      const result = await api.history(props.scope, props.branch.branch_id, before, signal);
      if (before === null && !signal.aborted) usage.value = result.usage;
      return result;
    });
    const address = () => ({ ...props.scope, branch_id: props.branch.branch_id });
    const transcript = usePage((before, signal) => api.transcript(address(), before, signal));
    const selected = ref<string | null>(null);
    const selectedTurn = ref<string | null>(null);
    const now = ref(Date.now());
    let clock: number | undefined;
    const detail = shallowRef<ChainNode | null>(null);
    const groups = computed(() => {
      const result = new Map<string, ChainNode[]>();
      for (const row of new Map(page.data.value.items.map((node) => [node.node_id, node])).values()) {
        const key = row.turn_id ?? row.node_id;
        const members = result.get(key) ?? [];
        members.push(row);
        result.set(key, members);
      }
      return result;
    });
    const allNodes = computed(() => [...new Map(
      page.data.value.items.map((node) => [node.node_id, node]),
    ).values()]);
    const selectedPath = computed(() => props.topology?.lanes.find(
      (lane) => lane.branch_id === props.branch.branch_id)?.path ?? []);
    const selectedNode = computed(() => allNodes.value.find((node) => node.node_id === selected.value)
      ?? (selectedPath.value.some((entry) => entry.node_id === selected.value)
        ? props.topology?.nodes.find((node) => node.node_id === selected.value) : undefined));
    const endpoint = computed(() => selectedTurn.value
      ? groups.value.get(selectedTurn.value)?.find((node) => node.settlement) : undefined);
    const forkPoint = computed(() => detail.value?.node_id === selected.value
      && detail.value?.fork_reason === null && detail.value.node_id !== endpoint.value?.node_id
      ? detail.value : null);

    function select(nodeId: string | null) {
      selected.value = nodeId;
      selectedTurn.value = selectedNode.value?.turn_id ?? null;
    }
    function selectStep(nodeId: string) {
      selected.value = nodeId;
    }
    function selectTurn(turnId: string) {
      selectedTurn.value = turnId;
      selected.value = null;
    }

    const triggerTime = computed(() => transcript.data.value.items.find((turn) =>
      turn.turn_id !== null && turn.turn_id === selectedTurn.value && !turn.position)?.submitted_at);

    const visibleTurns = computed(() => {
      const turns = new Map(transcript.data.value.items.map((turn) => [turn.position ? turn.delivery_id : turn.turn_id ?? turn.delivery_id, turn]));
      const timeline = new Map<string, { id: string; node?: ChainNode; at: string | null; turn?: TurnData }>();
      for (const [id, members] of groups.value) {
        const node = members[0];
        if (node) timeline.set(id, { id, node, at: node.recorded_at, turn: turns.get(id) });
      }
      for (const [id, turn] of turns) timeline.set(id, {
        id, node: timeline.get(id)?.node, at: turn.position ? turn.submitted_at : turn.started_at ?? turn.submitted_at, turn,
      });
      return [...timeline.values()].sort((a, b) =>
        (b.at ? Date.parse(b.at) : 0) - (a.at ? Date.parse(a.at) : 0));
    });

    async function refresh() {
      const prior = page.data.value;
      const head = props.branch.head_node_id;
      await page.read();
      if (head !== props.branch.head_node_id || page.error.value || !prior.items.length) return;
      const refreshed = page.data.value;
      const joined = new Set(refreshed.items.map((node) => node.node_id));
      if (prior.items.some((node) => joined.has(node.node_id))) {
        page.data.value = {
          ...refreshed, next: prior.next,
          items: [...refreshed.items, ...prior.items.filter((node) => !joined.has(node.node_id))],
        };
      }
    }
    onMounted(() => {
      void page.read().then(() => {
        if (props.initialNodeId) select(props.initialNodeId);
      });
      void transcript.read();
      clock = window.setInterval(() => { now.value = Date.now(); }, 1000);
    });
    onUnmounted(() => window.clearInterval(clock));
    watch(() => [props.branch.head_node_id, props.refreshVersion], () => {
      void refresh();
      void transcript.read();
    });
    return () => h("section", { "aria-label": "分支节点", "aria-busy": page.loading.value }, [
      notice(page.error.value),
      page.error.value && h("button", { type: "button", onClick: refresh }, "重试读取节点"),
      page.loading.value && !page.data.value.items.length && h("p", { role: "status" }, "正在读取分支节点…"),
      !page.loading.value && !page.error.value && !page.data.value.items.length && h("p", "此分支暂无节点。"),
      renderUsage("分支可见", usage.value),
      props.hideTrace && h("p", { class: "ac-muted" }, "请选择要显示的轨迹分支。"),
      !props.hideTrace && (allNodes.value.length || props.topology?.nodes.length) && h(ActionChainCanvas, {
        nodes: allNodes.value,
        topology: props.topology && (props.topology.lanes.length > 1
          || props.topology.lanes[0]?.branch_id !== props.branch.branch_id) ? props.topology : null,
        branchNames: props.branchNames, selected: selected.value,
        onSelect: (nodeId) => {
          if (nodeId === null || selectedPath.value.some((entry) => entry.node_id === nodeId)
              || allNodes.value.some((node) => node.node_id === nodeId)) select(nodeId);
          else {
            const lane = props.topology?.lanes.find((item) => item.path.some((entry) => entry.node_id === nodeId));
            if (lane) emit("browseNode", lane.branch_id, nodeId);
          }
        },
      }),
      h("section", { class: "ac-timeline", "aria-label": "分支时间概览" }, [
        h("h5", "分支时间概览"),
        notice(transcript.error.value),
        transcript.error.value && h("button", { type: "button", onClick: () => transcript.read() }, "重试读取时间概览"),
        h("ol", { class: "project-agent-session-history", "aria-label": "分支轮次" },
          visibleTurns.value.map(({ id, node, turn, at }) => {
            const isTurn = !!turn || !!node?.turn_id;
            const duration = turn ? elapsed(turn.started_at, turn.finished_at, now.value) : null;
            const active = turn && (turn.state === "processing" || turn.state === "pausing");
            const state = turn ? deliveryLabel(turn) : node ? chainNodeLabel(node) : "";
            return h("li", { key: id }, h("button", {
              type: "button", disabled: !node && !turn?.turn_id, "aria-pressed": isTurn ? selectedTurn.value === (turn?.turn_id ?? id) : selected.value === id,
              onClick: () => isTurn ? selectTurn(turn?.turn_id ?? id) : select(id),
            }, [
              h("strong", state),
              h("span", { class: "ac-muted" }, timeLabel(at)),
              turn?.finished_at && h("span", { class: "ac-muted" }, "完成 " + timeLabel(turn.finished_at)),
              duration && h("span", { class: "ac-muted" }, (active ? "已耗时 " : "耗时 ") + duration),
            ]));
          })),
        page.data.value.next !== null && h("button", {
          type: "button", disabled: page.loading.value, onClick: () => page.read(true),
        }, "加载更早节点"),
        transcript.data.value.next !== null && h("button", {
          type: "button", disabled: transcript.loading.value, onClick: () => transcript.read(true),
        }, "加载更早轮次"),
      ]),
      selectedTurn.value && h(ChainTurnDetail, {
        key: selectedTurn.value, api: props.api, host: props.host, scope: address(),
        turnId: selectedTurn.value, roomName: props.roomName, headId: props.branch.head_node_id,
        refreshVersion: props.refreshVersion, onSelectNode: selectStep,
      }),
      selected.value && h(ChainNodeDetail, {
        key: selected.value, api: props.api, scope: props.scope, nodeId: selected.value,
        branchId: props.branch.branch_id, headId: props.branch.head_node_id ?? undefined,
        turnLabel: triggerTime.value
          ? "轮次始于 " + timeLabel(triggerTime.value)
          : undefined,
        onLoaded: (node: ChainNode) => { detail.value = node; },
      }),
      (endpoint.value || forkPoint.value) && props.editable && h("form", {
        key: selected.value ?? undefined,
        class: "project-agent-session-controls",
        onSubmit: (event: SubmitEvent) => {
          const terminal_only = event.submitter?.getAttribute("value") !== "node" && !!endpoint.value;
          const node_id = (terminal_only ? endpoint.value : forkPoint.value)?.node_id;
          if (!node_id) return;
          submit(event, (data) => create.run("project-agent-chain-fork", {
            ...props.scope, branch_id: props.branch.branch_id, node_id, terminal_only,
            name: fieldValue(data, "name"),
          }, (value) => emit("forked", forkedBranch(value, node_id)), true));
        },
      }, [
        h("label", ["分支名称", h("input", { name: "name", maxlength: 128, required: true })]),
        endpoint.value && h("button", { type: "submit", value: "end", disabled: create.busy.value }, "从轮次结尾派生"),
        forkPoint.value && h("button", { type: "submit", value: "node", disabled: create.busy.value }, "从此节点派生"),
      ]),
      notice(create.error.value),
    ]);
  },
});
