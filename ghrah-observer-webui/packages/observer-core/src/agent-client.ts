// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

import { createAgentControlClient, type AgentControlClient } from "./agent-control.js";
import { HttpClient } from "./http.js";
import { useConnectionStore } from "./stores/connection.js";

export type AgentControlClientFactory = (projectId: string) => AgentControlClient;

let factory: AgentControlClientFactory | null = null;

/** 测试注入 Agent 资源客户端。传 null 恢复为按连接地址创建。 */
export function setAgentControlClientFactory(next: AgentControlClientFactory | null): void {
  factory = next;
}

/** 按项目创建只读 Agent 资源客户端。 */
export function agentControlClient(projectId: string): AgentControlClient {
  if (factory) return factory(projectId);
  const connection = useConnectionStore();
  const http = new HttpClient({
    baseUrl: connection.httpBaseUrl,
    token: connection.apiToken,
  });
  return createAgentControlClient(http, { projectId });
}
