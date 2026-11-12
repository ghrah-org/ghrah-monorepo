// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

import {
  AbilityTreeIdSchema,
  AgentAdminViewSchema,
  AgentListViewSchema,
  type AgentAdminView,
  type AgentListView,
} from "@ghrah/protocol";

import { HttpClient } from "./http.js";

export interface AgentControlClientOptions {
  /** 项目作用域。路径里的项目取自这里，不从响应里另找一个。 */
  projectId: string;
}

/** Agent 资源的只读客户端。创建、修改、删除和期望状态不在这里。 */
export interface AgentControlClient {
  list(): Promise<AgentListView>;
  agent(agentId: string): Promise<AgentAdminView>;
}

function rejectList(view: AgentListView, projectId: string): void {
  const mismatched =
    view.project_id !== projectId || view.agents.some((agent) => agent.project_id !== projectId);
  if (mismatched) throw new Error("Agent control target mismatch");
}

function rejectAgent(view: AgentAdminView, projectId: string, agentId: string): void {
  if (view.project_id !== projectId || view.specification.agent_id !== agentId) {
    throw new Error("Agent control target mismatch");
  }
}

/** 读取 Agent 列表和单体快照。只做传输与契约校验，不缓存。 */
export function createAgentControlClient(
  http: HttpClient,
  options: AgentControlClientOptions,
): AgentControlClient {
  const projectId = AbilityTreeIdSchema.parse(options.projectId);
  const base = `/api/v1/projects/${projectId}/agents`;

  return {
    async list() {
      const view = AgentListViewSchema.parse(await http.get<unknown>(base));
      rejectList(view, projectId);
      return view;
    },
    async agent(agentId) {
      const target = AbilityTreeIdSchema.parse(agentId);
      const view = AgentAdminViewSchema.parse(await http.get<unknown>(`${base}/${target}`));
      rejectAgent(view, projectId, target);
      return view;
    },
  };
}
