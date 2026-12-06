import type { ManagementApi, Page } from "./api.ts";

export interface AgentScope {
  project_id: string;
  agent_id: string;
}

export interface SessionScope extends AgentScope {
  session_id: string;
}

export interface ChainBranch {
  branch_id: string;
  session_id: string;
  name: string;
  head_node_id: string;
}

export const nodeLabels: Readonly<Record<string, string>> = {
  root: "会话起点", turn_started: "轮次开始", model_requested: "请求模型", model_replied: "模型回执",
  tool_requested: "请求工具", tool_returned: "工具回执", turn_completed: "轮次完成",
  turn_failed: "轮次失败", turn_interrupted: "轮次中断",
};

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
}

interface AbilityRef {
  package: string;
  version: string;
  member: string;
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

function rows<T>(input: unknown, decode: (item: unknown) => T) {
  if (!Array.isArray(input)) throw new TypeError("Agent 管理列表无效");
  return input.map(decode);
}

function branch(value: unknown, scope: SessionScope): ChainBranch {
  const data = record(value);
  if (data.session_id !== scope.session_id) throw new TypeError("分支会话不匹配");
  return {
    branch_id: text(data.branch_id), session_id: data.session_id,
    name: text(data.name), head_node_id: text(data.head_node_id),
  };
}

function node(value: unknown, scope: SessionScope, branchId: string): ChainNode {
  const data = record(value);
  if (data.session_id !== scope.session_id || data.branch_id !== branchId) throw new TypeError("节点归属不匹配");
  return {
    node_id: text(data.node_id), session_id: data.session_id, branch_id: data.branch_id,
    sequence: text(data.sequence), kind: text(data.kind), recorded_at: text(data.recorded_at),
    parent_node_id: nullable(data.parent_node_id), turn_id: nullable(data.turn_id),
    instance_id: nullable(data.instance_id), call_id: nullable(data.call_id),
    tool_name: nullable(data.tool_name), error_code: nullable(data.error_code),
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

export function agentManagerApi(api: ManagementApi) {
  return {
    async branches(scope: SessionScope, signal: AbortSignal) {
      const result = record(await api.call("project-agent-chain-branches", { ...scope }, signal));
      return rows(result.items, (item) => branch(item, scope));
    },
    async history(scope: SessionScope, branch_id: string, before: string | null, signal: AbortSignal): Promise<Page<ChainNode>> {
      const result = record(await api.call("project-agent-chain-history", { ...scope, branch_id, before }, signal));
      return { items: rows(result.items, (item) => node(item, scope, branch_id)), next: nullable(result.next_cursor), revision: null };
    },
    async node(scope: SessionScope, branchId: string, node_id: string, signal: AbortSignal) {
      const result = node(await api.call("project-agent-chain-node", { ...scope, node_id }, signal), scope, branchId);
      if (result.node_id !== node_id) throw new TypeError("节点标识不匹配");
      return result;
    },
    async abilities(scope: AgentScope, cursor: string | null, signal: AbortSignal): Promise<Page<AgentAbility>> {
      const after = cursor === null ? null : abilityRef(JSON.parse(cursor));
      const result = record(await api.call("project-agent-ability-list", { ...scope, cursor: after && { ...after } }, signal));
      const next = result.next_cursor === null ? null : JSON.stringify(abilityRef(result.next_cursor));
      return { items: rows(result.items, ability), next, revision: null };
    },
  };
}
