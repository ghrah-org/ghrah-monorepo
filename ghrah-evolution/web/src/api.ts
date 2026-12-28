// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

/**
 * 进化工作台的数据访问层。请求经 Observer 的 `host.request` 发往同源地址；
 * 这里只拼接真实 `/api/v1/evolution` 路由；能力目录读取 Core，模型端点目录读取
 * AgentConf。宿主门面不会注入
 * `x-evolution-token`：若后端启用 API token，必须由真实反代或独立部署处理。
 *
 * 与原始 `evolution.vue` 的差异仅在传输层：当前没有已接通的事件流代理，
 * 由调用方用原页保留的 2 秒视图轮询刷新，不伪造 SSE 数据。
 */

import type { ObserverHost } from "@ghrah/observer-web/host";
import type {
  AbilitySelection,
  ActionReply,
  CoreAbilityGroup,
  CreateTaskInput,
  EvolutionTaskList,
  EvolutionTaskView,
  ModelEndpoint,
  RawEvolutionTask,
  TrajectoryItem,
} from "./types.ts";

/** 插件只依赖宿主 request 门面；会话鉴权/同源包装由宿主完成。 */
export type EvolutionRequestHost = Pick<ObserverHost, "request">;

/** 页面额外从 connection.url 推导只读的 API 展示基址，不自行订阅事件。 */
export type EvolutionViewHost = Pick<ObserverHost, "request" | "connection">;

export const EVOLUTION_API = "/api/v1/evolution";
export const TASKS_PATH = `${EVOLUTION_API}/tasks?limit=100`;
export const TRAJECTORIES_PATH = `${EVOLUTION_API}/catalog/trajectories`;
export const ABILITIES_PATH = "/api/core/ability/catalog-groups";
export const MODELS_PATH = "/api/agentconf/endpoint-list";

interface AgentConfEndpointPage {
  items?: Array<{
    name: string;
    model_name: string;
    model_type: string;
    api_format: string;
  }>;
  next_cursor?: string | null;
}

export type EvolutionAction = "start" | "retry" | "cancel" | "adopt" | "rollback";

export function taskViewPath(taskId: string): string {
  return `${EVOLUTION_API}/tasks/${encodeURIComponent(taskId)}/view`;
}

export function taskActionPath(taskId: string, action: EvolutionAction): string {
  return `${EVOLUTION_API}/tasks/${encodeURIComponent(taskId)}/${action}`;
}

export function taskCreateBody(input: CreateTaskInput): {
  selections: Array<{ project_id: string; session_id: string }>;
  ability: AbilitySelection | null;
  model_endpoint: string | null;
  task_id: string | null;
  mode: "full" | "ingest";
} {
  const ability = input.ability;
  return {
    selections: input.selections.map((selection) => ({
      project_id: selection.project_id,
      session_id: selection.session_id,
    })),
    ability: ability
      ? {
          full_name: ability.full_name,
          version: ability.version,
          package_root: ability.package_root,
          package_digest: ability.package_digest,
          files: { ...ability.files },
        }
      : null,
    model_endpoint: input.model_endpoint,
    task_id: input.task_id,
    mode: input.mode,
  };
}

export function createEvolutionApi(host: EvolutionRequestHost) {
  async function get<T>(path: string): Promise<T> {
    return (await host.request(path)) as T;
  }

  return {
    listTasks(): Promise<EvolutionTaskList> {
      return get<EvolutionTaskList>(TASKS_PATH);
    },
    getTaskView(taskId: string): Promise<EvolutionTaskView> {
      return get<EvolutionTaskView>(taskViewPath(taskId));
    },
    listTrajectories(): Promise<TrajectoryItem[]> {
      return get<TrajectoryItem[]>(TRAJECTORIES_PATH);
    },
    async listAbilities(): Promise<CoreAbilityGroup[]> {
      const reply = (await host.request(ABILITIES_PATH, "POST", { body: {} })) as {
        groups?: CoreAbilityGroup[];
      };
      return reply.groups ?? [];
    },
    async listModels(): Promise<ModelEndpoint[]> {
      const models: ModelEndpoint[] = [];
      const seen = new Set<string>();
      let cursor: string | null = null;
      do {
        const reply = (await host.request(MODELS_PATH, "POST", {
          body: cursor === null ? {} : { cursor },
        })) as AgentConfEndpointPage;
        for (const item of reply.items ?? []) {
          if (item.model_type !== "llm") continue;
          models.push({
            name: item.name,
            model_name: item.model_name,
            api_format: item.api_format,
          });
        }
        cursor = reply.next_cursor ?? null;
        if (cursor !== null) {
          if (seen.has(cursor)) throw new Error("分页游标重复");
          seen.add(cursor);
        }
      } while (cursor !== null);
      return models;
    },
    async createTask(input: CreateTaskInput): Promise<RawEvolutionTask> {
      const body = taskCreateBody(input);
      return (await host.request(`${EVOLUTION_API}/tasks`, "POST", { body })) as RawEvolutionTask;
    },
    async runAction(taskId: string, action: EvolutionAction): Promise<ActionReply> {
      const reply = await host.request(taskActionPath(taskId, action), "POST");
      return (reply ?? {}) as ActionReply;
    },
  };
}

export type EvolutionApi = ReturnType<typeof createEvolutionApi>;
