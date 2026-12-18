import type { RoomBlock } from "./room/attachment-data.ts";
import { isRoomBlock } from "./room/attachment-data.ts";
import type { ManagementApi, Page } from "./api.ts";
import { isTurnData, turnSequence, type TurnData, turnStateLabels } from "./room/turn-data.ts";

export interface AgentScope {
  project_id: string;
  agent_id: string;
}

export interface BranchRoomScope extends AgentScope {
  room_id?: string;
}

export interface BranchScope extends BranchRoomScope {
  branch_id: string;
}

export interface BranchSummary {
  branch_id: string;
  name: string;
  head_node_id: string;
  archived: boolean;
  is_main: boolean;
}

export type ChainBranch = BranchSummary;

export interface DirectoryBranch extends ChainBranch {
  rooms: RoomBranchDelivery[];
  receivedAt?: string | null;
  activityAt?: string | null;
}

export interface RoomBranchDelivery {
  roomId: string;
  name: string;
  archived: boolean;
  revision: number;
  active: boolean;
  defaultBranchId: string | null;
}

export const nodeLabels: Readonly<Record<string, string>> = {
  init: "Agent 起点", root: "分支历史起点", turn_started: "轮次开始", turn_resumed: "轮次继续", model_requested: "请求模型", model_replied: "模型回执",
  model_dispatched: "已派发模型请求", model_received: "收到模型结果", model_interrupted: "模型尝试中断",
  input_pending: "等待人工输入", input_responded: "已收到答复", input_cancelled: "人工输入已取消",
  input_expired: "人工输入已过期", input_orphaned: "人工输入已失效",
  tool_requested: "请求工具", tool_received: "收到工具结果", tool_returned: "工具回执", turn_completed: "轮次完成",
  turn_failed: "轮次失败", turn_interrupted: "轮次中断", configuration_changed: "分支配置变更",
  message_adopted: "已采用消息", reply_adopted: "已采用回复", turn_paused: "轮次暂停", turn_resume_queued: "等待继续",
  summary_adopted: "分支上下文压缩",
};

export type BranchToolMode = "inherit" | "override" | "text_only";

export interface BranchConfigurationSnapshot {
  pendingRevision: string | null;
  source: string;
  endpointProfile: Record<string, unknown> | null;
  branch_id: string;
  head_node_id: string;
  tools: BranchTool[];
  tool_candidates: BranchToolCandidate[];
  tool_selection_editable: boolean;
  configuration: Record<string, unknown> & {
    model_endpoint: string | null; system_prompt: string; tool_mode: BranchToolMode;
    communication_timeout: number;
    bindings: { name: string; ref: AbilityRef; binding_id?: string }[];
    model_options: Record<string, unknown>;
  };
  endpointLimited: boolean;
  lastClaim: { declarations: string[]; exclusive: boolean } | null;
}

export interface ChainNode {
  node_id: string;
  branch_id: string | null;
  sequence: string;
  kind: string;
  recorded_at: string | null;
  parent_node_id: string | null;
  turn_id: string | null;
  instance_id: string | null;
  call_id: string | null;
  tool_name: string | null;
  error_code: string | null;
  settlement?: string | null;
  model_text?: string | null;
  fork_reason?: string | null;
  turn_usage?: BranchUsage | null;
  failureLog?: FailureLog | null;
}

export type BranchOrder = "message" | "activity";
export interface FailureLog {
  text: string;
  captured: boolean;
  next: number | null;
}
export interface ChainTopology {
  nodes: ChainNode[];
  forks: string[];
  lanes: {
    branch_id: string;
    head_node_id: string;
    truncated: boolean;
    path: { node_id: string; omitted: number }[];
  }[];
}

export interface TurnStep {
  iteration: number | null;
  attempt: number | null;
  tool_position: number | null;
  consumption: number | null;
  event_id: string;
  node_id: string | null;
  kind: string;
  tool_name: string | null;
  error_code: string | null;
  recorded_at: string;
  output: string | null;
}

export interface ChainTurn {
  turn_id: string;
  sequence: string;
  text: string;
  blocks: readonly RoomBlock[];
  state: keyof typeof turnStateLabels | "clipped";
  submitted_at: string | null;
  started_at: string | null;
  finished_at: string | null;
  room_id: string | null;
  senderId: string;
  senderIsAgent: boolean;
  reply: string | null;
  usage: BranchUsage | null;
  calls: { completed: number; running: number; pending: number };
  received_count: number;
  steps: TurnStep[];
  next: string | null;
}

export function chainNodeLabel(node: ChainNode): string {
  if (node.kind === "model_replied" && node.error_code) {
    return node.error_code === "MODEL_INCOMPLETE" ? "模型响应未完成" : "模型步骤失败";
  }
  return nodeLabels[node.kind] ?? node.kind;
}

type AbilityRef = {
  package: string;
  version: string;
  member: string;
};

export interface BranchTool {
  name: string;
  ref: AbilityRef;
  declared: boolean;
  reason: string | null;
  executor_registered: boolean;
}

export interface BranchToolCandidate {
  ref: AbilityRef;
  aliases: string[];
  binding_ids: Record<string, string>;
  executor_registered: boolean;
}

export interface AgentAbility {
  ref: AbilityRef;
  description: string;
  kind: "operation" | "skill" | "mcp";
  visible: boolean;
  bind: boolean;
  available: boolean;
  problem: string | null;
  versions: string[];
  allowed?: boolean;
  source?: string | null;
  grantable?: boolean;
  bindable?: boolean;
  bindings: string[];
}

function record(value: unknown): Record<string, unknown> {
  if (value === null || typeof value !== "object" || Array.isArray(value)) throw new TypeError("Agent 管理回执无效");
  return value as Record<string, unknown>;
}

function text(value: unknown): string {
  if (typeof value !== "string") throw new TypeError("Agent 管理回执字段无效");
  return value;
}

function nullable(value: unknown) {
  return value === null ? null : text(value);
}

function count(value: unknown): number {
  if (typeof value !== "number" || !Number.isSafeInteger(value) || value < 0) {
    throw new TypeError("分支用量数值无效");
  }
  return value;
}

function tokenCount(value: unknown): number | null {
  return value === null ? null : count(value);
}

function rows<T>(input: unknown, decode: (item: unknown) => T) {
  if (!Array.isArray(input)) throw new TypeError("Agent 管理列表无效");
  return input.map(decode);
}

function branchSummary(data: Record<string, unknown>): BranchSummary {
  return {
    branch_id: text(data.branch_id), name: text(data.name), head_node_id: text(data.head_node_id),
    archived: data.archived === true, is_main: (data.is_main ?? (data.name === "main")) === true,
  };
}

export function branchRecord(value: unknown, scope?: BranchScope): ChainBranch {
  const data = record(value);
  if (scope && data.branch_id !== scope.branch_id) throw new TypeError("分支标识不匹配");
  return branchSummary(data);
}

function roomDelivery(value: unknown): RoomBranchDelivery | null {
  if (value == null) return null;
  const room = record(value);
  if (typeof room.active !== "boolean" || typeof room.archived !== "boolean") {
    throw new TypeError("Room 分支投递状态无效");
  }
  return {
    roomId: text(room.room_id), name: text(room.name), archived: room.archived,
    revision: count(room.revision), active: room.active && !room.archived,
    defaultBranchId: nullable(room.default_branch_id),
  };
}

function node(value: unknown): ChainNode {
  const data = record(value);
  return {
    node_id: text(data.node_id), branch_id: nullable(data.branch_id),
    sequence: text(data.sequence), kind: text(data.kind), recorded_at: nullable(data.recorded_at),
    parent_node_id: nullable(data.parent_node_id), turn_id: nullable(data.turn_id),
    instance_id: nullable(data.instance_id), call_id: nullable(data.call_id),
    tool_name: nullable(data.tool_name), error_code: nullable(data.error_code),
    settlement: nullable(data.settlement ?? null),
    ...(data.model_text !== undefined ? { model_text: nullable(data.model_text) } : {}),
    ...(data.fork_reason !== undefined ? { fork_reason: nullable(data.fork_reason) } : {}),
    ...(data.turn_usage !== undefined ? { turn_usage: branchUsage(data.turn_usage) } : {}),
    ...(data.failure_log !== undefined ? { failureLog: failureLog(data.failure_log) } : {}),
  };
}

function failureLog(value: unknown): FailureLog | null {
  if (value === null) return null;
  const data = record(value);
  if (typeof data.captured !== "boolean") throw new TypeError("日志范围回执无效");
  return { text: text(data.text), captured: data.captured,
    next: data.next_offset === null ? null : count(data.next_offset) };
}

function turnInspection(value: unknown, scope: BranchScope, turnId: string): ChainTurn {
  const data = record(value);
  const state = text(data.state);
  if (data.turn_id !== turnId || data.agent_id !== scope.agent_id || data.branch_id !== scope.branch_id
      || (scope.room_id !== undefined && data.room_id !== scope.room_id) || !turnSequence(data.sequence)
      || (state !== "clipped" && !Object.hasOwn(turnStateLabels, state))
      || typeof data.sender_is_agent !== "boolean"
      || !Array.isArray(data.blocks) || !data.blocks.every(isRoomBlock)) throw new TypeError("轮次回执无效");
  const calls = record(data.calls);
  return {
    turn_id: turnId, sequence: data.sequence, state: state as ChainTurn["state"],
    text: text(data.text), blocks: data.blocks,
    room_id: nullable(data.room_id), senderId: text(data.sender_id), senderIsAgent: data.sender_is_agent,
    submitted_at: nullable(data.submitted_at), started_at: nullable(data.started_at),
    finished_at: nullable(data.finished_at),
    reply: data.reply === null ? null : text(record(data.reply).text), usage: branchUsage(data.usage),
    calls: { completed: count(calls.completed), running: count(calls.running), pending: count(calls.pending) },
    received_count: count(data.received_count),
    steps: rows(data.steps, (value) => {
      const step = record(value);
      return { event_id: text(step.event_id), node_id: nullable(step.node_id), kind: text(step.kind), tool_name: nullable(step.tool_name),
        iteration: step.iteration == null ? null : count(step.iteration),
        attempt: step.attempt == null ? null : count(step.attempt),
        tool_position: step.tool_position == null ? null : count(step.tool_position),
        consumption: step.consumption == null ? null : count(step.consumption),
        error_code: nullable(step.error_code), recorded_at: text(step.recorded_at), output: nullable(step.output) };
    }),
    next: nullable(data.next_before),
  };
}

function abilityRef(value: unknown): AbilityRef {
  const data = record(value);
  return { package: text(data.package), version: text(data.version), member: text(data.member) };
}

function ability(value: unknown): AgentAbility {
  const data = record(value);
  if (typeof data.visible !== "boolean" || typeof data.bind !== "boolean" || typeof data.available !== "boolean") {
    throw new TypeError("实例成员回执无效");
  }
  const kind = text(data.kind);
  if (kind !== "operation" && kind !== "skill" && kind !== "mcp") throw new TypeError("实例成员类型无效");
  return {
    ref: abilityRef(data.ref), description: text(data.description), kind,
    visible: data.visible, bind: data.bind, bindable: data.bindable === true, available: data.available, problem: nullable(data.problem),
    versions: rows(data.versions, text), bindings: rows(data.bindings, text),
  };
}

function branchTool(value: unknown): BranchTool {
  const row = record(value);
  if (typeof row.declared !== "boolean" || typeof row.executor_registered !== "boolean") {
    throw new TypeError("分支工具状态无效");
  }
  return {
    name: text(row.name), ref: abilityRef(row.ref), declared: row.declared,
    reason: nullable(row.reason), executor_registered: row.executor_registered,
  };
}

function toolCandidate(value: unknown): BranchToolCandidate {
  const row = record(value);
  if (typeof row.executor_registered !== "boolean") throw new TypeError("分支工具候选无效");
  return {
    ref: abilityRef(row.ref), aliases: rows(row.aliases, text),
    binding_ids: Object.fromEntries(Object.entries(record(row.binding_ids ?? {}))
      .map(([name, id]) => [name, text(id)])),
    executor_registered: row.executor_registered,
  };
}

export function branchConfiguration(value: unknown, branchId: string): BranchConfigurationSnapshot {
  const snapshot = record(value);
  if (snapshot.branch_id !== branchId) throw new TypeError("分支配置回执归属不符");
  const configuration = record(snapshot.pending_configuration ?? snapshot.configuration);
  const communicationTimeout = configuration.communication_timeout;
  if (typeof communicationTimeout !== "number" || !Number.isFinite(communicationTimeout) || communicationTimeout < -1) {
    throw new TypeError("分支模型步骤超时无效");
  }
  const toolMode = configuration.tool_mode ?? "override";
  if (toolMode !== "inherit" && toolMode !== "override" && toolMode !== "text_only") {
    throw new TypeError("分支工具策略无效");
  }
  const resolution = snapshot.tool_resolution == null ? null : record(snapshot.tool_resolution);
  const claimed = snapshot.last_claim == null ? null : record(snapshot.last_claim);
  return {
    branch_id: branchId,
    source: snapshot.origin === "node" ? "来源为分支配置节点" : "来源为该分支的初始配置",
    endpointProfile: snapshot.endpoint_profile == null ? null : record(snapshot.endpoint_profile),
    head_node_id: text(snapshot.head_node_id),
    pendingRevision: nullable(snapshot.configuration_revision ?? null),
    tools: rows(snapshot.pending_tools ?? snapshot.tools, branchTool),
    tool_candidates: rows(snapshot.tool_candidates, toolCandidate),
    endpointLimited: resolution?.declaration_limit === "ENDPOINT_TOOLS_UNSUPPORTED",
    lastClaim: claimed === null ? null : {
      declarations: rows(claimed.declarations, (value) => text(record(value).name)),
      exclusive: claimed.exclusive === true,
    },
    tool_selection_editable: snapshot.tool_selection_editable === true,
    configuration: {
      ...configuration,
      bindings: rows(configuration.bindings, (value) => {
        const binding = record(value);
        return {
          name: text(binding.name), ref: abilityRef(binding.ref),
          ...(binding.binding_id == null ? {} : { binding_id: text(binding.binding_id) }),
        };
      }),
      tool_mode: toolMode,
      communication_timeout: communicationTimeout,
      model_endpoint: nullable(configuration.model_endpoint),
      model_options: record(configuration.model_options ?? {}),
      system_prompt: text(configuration.system_prompt),
    },
  };
}

export function agentManagerApi(api: ManagementApi) {
  return {
    async roomBranches(scope: AgentScope & { room_id: string }, signal: AbortSignal) {
      const branches = new Map<string, BranchSummary>();
      const cursors = new Set<string>();
      let cursor: string | null = null;
      let delivery: RoomBranchDelivery | null = null;
      do {
        const result = record(await api.call("project-agent-branch-directory", { ...scope, cursor }, signal));
        delivery = roomDelivery(result.room_delivery);
        if (delivery?.roomId !== scope.room_id) throw new TypeError("Room 投递配置不匹配");
        const page = rows(result.items, (value) => branchRecord(value));
        for (const branch of page) branches.set(branch.branch_id, branch);
        cursor = nullable(result.next_cursor);
        if (cursor !== null) {
          if (cursors.has(cursor)) throw new TypeError("Room 分支分页游标重复");
          cursors.add(cursor);
        }
      } while (cursor !== null);
      return { items: [...branches.values()], delivery };
    },
    async joinBranches(scope: AgentScope, roomId: string, cursor: string | null, signal: AbortSignal):
      Promise<Page<BranchSummary>> {
      const result = record(await api.call("project-agent-branch-directory", {
        ...scope, join_room_id: roomId, cursor,
      }, signal));
      const items = rows(result.items, (value) => branchRecord(value)).filter((item) => !item.archived);
      return { items, next: nullable(result.next_cursor), revision: null };
    },
    async branchDirectory(scope: AgentScope, cursor: string | null, signal: AbortSignal, order?: BranchOrder): Promise<Page<DirectoryBranch>> {
      const result = record(await api.call("project-agent-branch-directory", { ...scope, cursor, ...(order ? { order } : {}) }, signal));
      return { items: directoryBranches(result), next: nullable(result.next_cursor), revision: null };
    },
    async branch(scope: AgentScope, branch_id: string, signal: AbortSignal): Promise<DirectoryBranch | undefined> {
      const result = record(await api.call("project-agent-branch-directory", { ...scope, branch_id }, signal));
      return directoryBranches(result).find((item) => item.branch_id === branch_id);
    },
    async transcript(scope: BranchScope, before: string | null, signal: AbortSignal): Promise<Page<TurnData>> {
      const result = record(await api.call("project-agent-branch-transcript", { ...scope, before }, signal));
      if (!Array.isArray(result.turns) || !result.turns.every(isTurnData)
          || result.turns.some((turn) => turn.agent_id !== scope.agent_id)
          || (result.next_before !== null && !turnSequence(result.next_before))) {
        throw new TypeError("分支对话回执无效");
      }
      return { items: [...result.turns].reverse(), next: result.next_before, revision: null };
    },
    async history(scope: BranchRoomScope, branch_id: string, before: string | null, signal: AbortSignal): Promise<Page<ChainNode> & { usage: BranchUsage | null }> {
      const result = record(await api.call("project-agent-chain-history", { ...scope, branch_id, before }, signal));
      return {
        items: rows(result.items, node), next: nullable(result.next_cursor),
        revision: null, usage: branchUsage(result.usage),
      };
    },
    async node(scope: BranchScope, node_id: string, signal: AbortSignal, diagnostic_after?: number) {
      const result = node(await api.call("project-agent-chain-node", { ...scope, node_id, ...(diagnostic_after === undefined ? {} : { diagnostic_after }) }, signal));
      if (result.node_id !== node_id) throw new TypeError("节点标识不匹配");
      return result;
    },
    async topology(scope: AgentScope, entries: ReadonlyArray<DirectoryBranch>, signal: AbortSignal): Promise<ChainTopology> {
      const branches = entries.map((entry) => ({
        branch_id: entry.branch_id,
      }));
      const result = record(await api.call("project-agent-chain-topology", { ...scope, branches }, signal));
      if (result.agent_id !== scope.agent_id) throw new TypeError("轨迹 Agent 不匹配");
      const nodes = rows(result.nodes, node);
      const ids = new Set(nodes.map((item) => item.node_id));
      const lanes = rows(result.lanes, (value) => {
        const lane = record(value);
        if (typeof lane.truncated !== "boolean") throw new TypeError("轨迹范围无效");
        const path = rows(lane.path, (value) => {
          const entry = record(value);
          const node_id = text(entry.node_id);
          if (!ids.has(node_id)) throw new TypeError("轨迹节点缺失");
          return { node_id, omitted: count(entry.omitted) };
        });
        const head_node_id = text(lane.head_node_id);
        if (head_node_id !== path[0]?.node_id) throw new TypeError("轨迹链头无效");
        return { branch_id: text(lane.branch_id), head_node_id, truncated: lane.truncated, path };
      });
      if (lanes.length !== branches.length || lanes.some((lane, i) => lane.branch_id !== branches[i]?.branch_id)) {
        throw new TypeError("轨迹分支不匹配");
      }
      const forks = rows(result.fork_node_ids, text);
      if (forks.some((id) => !ids.has(id))) throw new TypeError("轨迹分叉节点缺失");
      return { nodes, lanes, forks };
    },
    async turn(scope: BranchScope, turn_id: string, signal: AbortSignal, before_step?: string) {
      return turnInspection(await api.call("project-agent-chain-turn", { ...scope, turn_id, ...(before_step ? { before_step } : {}) }, signal), scope, turn_id);
    },
    async branchCompactionStatus(scope: BranchScope, signal: AbortSignal): Promise<BranchCompactionStatus> {
      const status = record(await api.call("project-agent-branch-compaction-status", { ...scope }, signal));
      if (status.branch_id !== scope.branch_id) {
        throw new TypeError("压缩状态分支不匹配");
      }
      const summary = status.summary === null ? null : record(status.summary);
      const budget = status.budget == null ? null : record(status.budget);
      const usage = status.usage === undefined ? {} : record(status.usage);
      return {
        modelEndpoint: nullable(status.model_endpoint ?? null),
        request: status.request === null ? null : compaction(status.request, scope),
        summary: summary && {
          nodeId: text(summary.node_id), throughSequence: text(summary.through_sequence),
          modelEndpoint: nullable(summary.model_endpoint ?? null),
        },
        budget: budget && {
          encodedBytes: count(budget.encoded_bytes), ipcLimitBytes: tokenCount(budget.ipc_limit_bytes),
          inputTokens: tokenCount(budget.estimated_input_tokens),
          windowTokens: tokenCount(budget.context_window_tokens),
          reservedOutputTokens: count(budget.reserved_output_tokens),
          modelEndpoint: nullable(budget.model_endpoint),
          observedAt: nullable(budget.observed_at ?? null),
          threshold: tokenCount(budget.compaction_threshold ?? null),
        },
        automatic: automaticCompaction(status.automatic ?? null),
        usage: { dialogue: branchUsage(usage.dialogue), compaction: branchUsage(usage.compaction) },
      };
    },
    async abilities(scope: AgentScope, cursor: string | null, signal: AbortSignal): Promise<Page<AgentAbility>> {
      const after = cursor === null ? null : abilityRef(JSON.parse(cursor));
      const result = record(await api.call("project-agent-ability-list", { ...scope, cursor: after && { ...after } }, signal));
      const next = result.next_cursor === null ? null : JSON.stringify(abilityRef(result.next_cursor));
      return { items: rows(result.items, ability), next, revision: null };
    },
  };
}

function directoryBranches(result: Record<string, unknown>): DirectoryBranch[] {
  const rooms = rows(result.room_deliveries, roomDelivery).filter((room) => room !== null);
  return rows(result.items, (value) => {
    const data = record(value);
    return {
      receivedAt: nullable(data.received_at ?? null),
      activityAt: nullable(data.activity_at ?? null),
      ...branchRecord(data), rooms,
    };
  });
}

export function forkedBranch(value: unknown, nodeId: string): ChainBranch {
  const data = record(value);
  const result = branchRecord(data);
  if (result.head_node_id !== nodeId && data.init_node_id !== nodeId) {
    throw new TypeError("分支起点不匹配");
  }
  return result;
}

export interface BranchCompactionStatus {
  modelEndpoint: string | null;
  request: CompactionReceipt | null;
  summary: { nodeId: string; throughSequence: string; modelEndpoint: string | null } | null;
  budget: {
    encodedBytes: number;
    ipcLimitBytes: number | null;
    observedAt: string | null;
    threshold: number | null;
    inputTokens: number | null;
    windowTokens: number | null;
    reservedOutputTokens: number;
    modelEndpoint: string | null;
  } | null;
  automatic: {
    state: "running" | "compacted" | "unchanged" | "failed" | "interrupted";
    reason: string | null;
  } | null;
  usage: { dialogue: BranchUsage | null; compaction: BranchUsage | null };
}

export interface BranchUsage {
  calls: number;
  measuredCalls: number;
  inputTokens: number | null;
  outputTokens: number | null;
}

function branchUsage(value: unknown): BranchUsage | null {
  if (value == null) return null;
  const row = record(value);
  return {
    calls: count(row.calls), measuredCalls: count(row.measured_calls),
    inputTokens: tokenCount(row.input_tokens), outputTokens: tokenCount(row.output_tokens),
  };
}

function automaticCompaction(value: unknown): BranchCompactionStatus["automatic"] {
  if (value === null) return null;
  const { state, reason } = record(value);
  switch (state) {
    case "running": case "compacted": case "unchanged": case "failed": case "interrupted":
      return { state, reason: nullable(reason) };
    default:
      throw new TypeError("自动压缩状态无效");
  }
}

export type CompactionReceipt =
  | { requestId: string; state: "queued" | "running" }
  | { requestId: string; state: "done"; outcome: "compacted" | "unchanged" }
  | { requestId: string; state: "failed"; error: string };

export function compaction(value: unknown, scope: BranchScope): CompactionReceipt {
  const data = record(value);
  if (data.branch_id !== scope.branch_id) throw new TypeError("压缩回执分支不匹配");
  const requestId = text(data.request_id);
  if (data.state === "running" || data.state === "queued") return { requestId, state: data.state };
  if (data.state === "done" && (data.outcome === "compacted" || data.outcome === "unchanged")) {
    return { requestId, state: data.state, outcome: data.outcome };
  }
  if (data.state === "failed") return { requestId, state: data.state, error: text(data.error) };
  throw new TypeError("压缩状态无效");
}
