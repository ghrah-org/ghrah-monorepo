import type { AgentSession, ManagementApi, Page } from "./api.ts";

export interface AgentScope {
  project_id: string;
  agent_id: string;
}

export interface SessionScope extends AgentScope {
  session_id: string;
}

export interface BranchScope extends SessionScope {
  branch_id: string;
}

export interface BranchSummary {
  branch_id: string;
  name: string;
  head_node_id: string;
  archived: boolean;
  is_main: boolean;
}

export interface ChainBranch extends BranchSummary {
  session_id: string;
}

export interface DirectoryBranch extends ChainBranch {
  delivery: RoomBranchDelivery | null;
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
  root: "会话起点", turn_started: "轮次开始", turn_resumed: "轮次继续", model_requested: "请求模型", model_replied: "模型回执",
  tool_requested: "请求工具", tool_returned: "工具回执", turn_completed: "轮次完成",
  turn_failed: "轮次失败", turn_interrupted: "轮次中断", configuration_changed: "分支配置变更",
  summary_adopted: "分支上下文压缩",
};

export type BranchToolMode = "inherit" | "override" | "text_only";

export interface BranchConfigurationSnapshot {
  source: string;
  endpointProfile: Record<string, unknown> | null;
  branch_id: string;
  head_node_id: string;
  tools: BranchTool[];
  tool_candidates: BranchToolCandidate[];
  tool_selection_editable: boolean;
  configuration: Record<string, unknown> & {
    model_endpoint: string | null; system_prompt: string; tool_mode: BranchToolMode;
    bindings: { name: string; ref: AbilityRef; binding_id?: string }[];
    model_options: Record<string, unknown>;
  };
  endpointLimited: boolean;
  lastClaim: { declarations: string[]; exclusive: boolean } | null;
}

export interface ChainNode {
  node_id: string;
  session_id: string;
  branch_id: string;
  sequence: string;
  kind: string;
  recorded_at: string;
  parent_node_id: string | null;
  turn_id: string | null;
  instance_id: string | null;
  call_id: string | null;
  tool_name: string | null;
  error_code: string | null;
  model_text?: string | null;
  fork_reason?: string | null;
  turn_usage?: BranchUsage | null;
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
  allowed: boolean;
  source: string | null;
  grantable: boolean;
  bindable: boolean;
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

export function branchRecord(value: unknown, scope?: SessionScope): ChainBranch {
  const data = record(value);
  if (scope && data.session_id !== scope.session_id) throw new TypeError("分支会话不匹配");
  return { ...branchSummary(data), session_id: text(data.session_id) };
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

function node(value: unknown, scope: SessionScope): ChainNode {
  const data = record(value);
  if (data.session_id !== scope.session_id) throw new TypeError("节点归属不匹配");
  return {
    node_id: text(data.node_id), session_id: data.session_id, branch_id: text(data.branch_id),
    sequence: text(data.sequence), kind: text(data.kind), recorded_at: text(data.recorded_at),
    parent_node_id: nullable(data.parent_node_id), turn_id: nullable(data.turn_id),
    instance_id: nullable(data.instance_id), call_id: nullable(data.call_id),
    tool_name: nullable(data.tool_name), error_code: nullable(data.error_code),
    ...(data.model_text !== undefined ? { model_text: nullable(data.model_text) } : {}),
    ...(data.fork_reason !== undefined ? { fork_reason: nullable(data.fork_reason) } : {}),
    ...(data.turn_usage !== undefined ? { turn_usage: branchUsage(data.turn_usage) } : {}),
  };
}

function abilityRef(value: unknown): AbilityRef {
  const data = record(value);
  return { package: text(data.package), version: text(data.version), member: text(data.member) };
}

function ability(value: unknown): AgentAbility {
  const data = record(value);
  if (typeof data.allowed !== "boolean" || typeof data.grantable !== "boolean" || typeof data.bindable !== "boolean") {
    throw new TypeError("能力授权回执无效");
  }
  return {
    ref: abilityRef(data), description: text(data.description),
    allowed: data.allowed, grantable: data.grantable, bindable: data.bindable,
    source: nullable(data.source), bindings: rows(data.bindings, text),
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
  const configuration = record(snapshot.configuration);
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
    tools: rows(snapshot.tools, branchTool),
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
        const result = record(await api.call("project-agent-chain-branches", { ...scope, cursor }, signal));
        delivery = roomDelivery(result.room_delivery);
        if (delivery?.roomId !== scope.room_id) throw new TypeError("分支的 Room 归属不匹配");
        const page = rows(result.items, (value) => {
          const row = record(value);
          if (row.room_id !== scope.room_id) throw new TypeError("分支的 Room 归属不匹配");
          return branchSummary(row);
        });
        for (const branch of page) branches.set(branch.branch_id, branch);
        cursor = nullable(result.next_cursor);
        if (cursor !== null) {
          if (cursors.has(cursor)) throw new TypeError("Room 分支分页游标重复");
          cursors.add(cursor);
        }
      } while (cursor !== null);
      return { items: [...branches.values()], delivery };
    },
    async branches(scope: SessionScope, signal: AbortSignal) {
      const result = record(await api.call("project-agent-chain-branches", { ...scope }, signal));
      return { items: rows(result.items, (item) => branchRecord(item, scope)), delivery: roomDelivery(result.room_delivery) };
    },
    async branchDirectory(scope: AgentScope, cursor: string | null, signal: AbortSignal): Promise<Page<DirectoryBranch>> {
      const result = record(await api.call("project-agent-chain-branches", { ...scope, cursor }, signal));
      return { items: rows(result.items, (item) => {
        const row = record(item);
        return { ...branchRecord(row), delivery: roomDelivery(row.room_delivery) };
      }), next: nullable(result.next_cursor), revision: null };
    },
    async history(scope: SessionScope, branch_id: string, before: string | null, signal: AbortSignal): Promise<Page<ChainNode> & { usage: BranchUsage | null }> {
      const result = record(await api.call("project-agent-chain-history", { ...scope, branch_id, before }, signal));
      return {
        items: rows(result.items, (item) => node(item, scope)), next: nullable(result.next_cursor),
        revision: null, usage: branchUsage(result.usage),
      };
    },
    async node(scope: BranchScope, node_id: string, signal: AbortSignal) {
      const result = node(await api.call("project-agent-chain-node", { ...scope, node_id }, signal), scope);
      if (result.node_id !== node_id) throw new TypeError("节点标识不匹配");
      return result;
    },
    async compactionStatus(scope: SessionScope, request_id: string, signal: AbortSignal) {
      const value = compaction(await api.call("project-agent-context-status", { ...scope, request_id }, signal), scope);
      if (value.requestId !== request_id) throw new TypeError("压缩请求标识不匹配");
      return value;
    },
    async branchCompactionStatus(scope: BranchScope, signal: AbortSignal): Promise<BranchCompactionStatus> {
      const status = record(await api.call("project-agent-branch-compaction-status", { ...scope }, signal));
      if (status.session_id !== scope.session_id || status.branch_id !== scope.branch_id) {
        throw new TypeError("压缩状态分支不匹配");
      }
      const summary = status.summary === null ? null : record(status.summary);
      const budget = status.budget == null ? null : record(status.budget);
      const usage = status.usage === undefined ? {} : record(status.usage);
      return {
        request: status.request === null ? null : compaction(status.request, scope),
        summary: summary && {
          nodeId: text(summary.node_id), throughSequence: text(summary.through_sequence),
          modelEndpoint: nullable(summary.model_endpoint ?? null),
        },
        budget: budget && {
          encodedBytes: count(budget.encoded_bytes), ipcLimitBytes: count(budget.ipc_limit_bytes),
          inputTokens: tokenCount(budget.estimated_input_tokens),
          windowTokens: tokenCount(budget.context_window_tokens),
          reservedOutputTokens: count(budget.reserved_output_tokens),
          modelEndpoint: nullable(budget.model_endpoint),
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

export function createdContext(value: unknown): AgentSession {
  const data = record(value);
  if (data.room !== null) throw new TypeError("新建上下文必须是独立会话");
  return { session_id: text(data.session_id), name: text(data.name), room: null };
}

export function forkedBranch(value: unknown, scope: SessionScope, nodeId: string): ChainBranch {
  const result = branchRecord(value, scope);
  if (result.head_node_id !== nodeId) throw new TypeError("分支起点不匹配");
  return result;
}

export interface BranchCompactionStatus {
  request: CompactionReceipt | null;
  summary: { nodeId: string; throughSequence: string; modelEndpoint: string | null } | null;
  budget: {
    encodedBytes: number;
    ipcLimitBytes: number;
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

export function compaction(value: unknown, scope: SessionScope): CompactionReceipt {
  const data = record(value);
  if (data.session_id !== scope.session_id) throw new TypeError("压缩回执会话不匹配");
  if ("branch_id" in scope && data.branch_id !== scope.branch_id) throw new TypeError("压缩回执分支不匹配");
  const requestId = text(data.request_id);
  if (data.state === "running" || data.state === "queued") return { requestId, state: data.state };
  if (data.state === "done" && (data.outcome === "compacted" || data.outcome === "unchanged")) {
    return { requestId, state: data.state, outcome: data.outcome };
  }
  if (data.state === "failed") return { requestId, state: data.state, error: text(data.error) };
  throw new TypeError("压缩状态无效");
}
