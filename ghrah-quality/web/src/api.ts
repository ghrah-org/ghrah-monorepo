// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

/**
 * 质检数据访问层：严格复刻 origin `useQualityCheck.ts` 的 `/api/v1/quality`
 * 路径、查询参数、POST body、token 头与 `{code, detail}` 错误映射。
 * 嵌入环境走 Observer `host.request`；独立部署用 `createFetchTransport`。
 */

import type { ObserverHost, ObserverJson } from "@ghrah/observer-web/host";
import type {
  CreateQualityTaskBody,
  CreateQualityTaskInput,
  QualityCheckReportView,
  QualityCheckStatusView,
  QualityCheckSummaryView,
  QualityEndpointOption,
  QualitySkillOption,
  RawConfigPayload,
  RawEndpointsPayload,
  RawGroup,
  RawGroupsPayload,
  RawTasksPayload,
} from "./types.ts";

export const QUALITY_API_PREFIX = "/api/v1/quality";
export const ENDPOINTS_PATH = "/api/v1/agentconf/endpoints";
export const SKILLS_PATH = "/api/v1/ability-package-groups";
export const POLL_INTERVAL_MS = 1500;

export type QualityRequestInit = {
  method?: "GET" | "POST";
  /** 仅允许可 JSON 序列化的 Observer 契约值，避免向宿主传递未类型化对象。 */
  body?: ObserverJson;
  headers?: Record<string, string>;
};

/** 传输层只做路径拼接和鉴权；不改变业务路径。 */
export interface QualityTransport {
  request(path: string, init?: QualityRequestInit): Promise<unknown>;
}

export class QualityApiError extends Error {
  readonly code: string;
  readonly detail: string;
  readonly status: number;

  constructor(code: string, message: string, status = 0) {
    super(message);
    this.name = "QualityApiError";
    this.code = code;
    this.detail = message;
    this.status = status;
  }
}

type UnknownRecord = Record<string, unknown>;

function isRecord(value: unknown): value is UnknownRecord {
  return value !== null && typeof value === "object";
}

function stringField(record: UnknownRecord, key: string): string {
  const value = record[key];
  return typeof value === "string" ? value : "";
}

/** 把 HTTP 错误体（`{detail}` / `{detail:{code,detail}}` / `{error,message}`）映射成错误。 */
export function parseErrorPayload(payload: unknown, status: number, statusText = ""): QualityApiError {
  let code = `http_${status}`;
  let detail = statusText || `HTTP ${status}`;
  const outer = isRecord(payload) ? payload : null;
  const body = outer && "detail" in outer ? outer.detail : payload;
  if (isRecord(body)) {
    const nextCode = stringField(body, "code") || stringField(body, "error");
    const nextDetail = stringField(body, "detail") || stringField(body, "message");
    if (nextCode) code = nextCode;
    if (nextDetail) detail = nextDetail;
  } else if (typeof body === "string" && body) {
    detail = body;
  } else if (outer) {
    const nextCode = stringField(outer, "error");
    const nextDetail = stringField(outer, "message");
    if (nextCode) code = nextCode;
    if (nextDetail) detail = nextDetail;
  }
  return new QualityApiError(code, detail, status);
}

/** 把 host/fetch/未知异常统一映射为带 code/detail 的错误。 */
export function toQualityApiError(cause: unknown): QualityApiError {
  if (cause instanceof QualityApiError) return cause;
  if (isRecord(cause)) {
    const status = typeof cause.status === "number" ? cause.status : 0;
    const code = stringField(cause, "code") || stringField(cause, "error");
    const detail =
      stringField(cause, "detail") || stringField(cause, "message") || (cause instanceof Error ? cause.message : "");
    if (code || detail) return new QualityApiError(code || "error", detail || code, status);
  }
  if (cause instanceof Error) return new QualityApiError("error", cause.message, 0);
  return new QualityApiError("error", String(cause), 0);
}

/** 面板通知显示的文本：原页显示 detail/message。 */
export function errorText(cause: unknown): string {
  const mapped = toQualityApiError(cause);
  return mapped.detail || mapped.code;
}

/** 保留原路径、原方法、Content-Type 与可选 Bearer token 的直接 HTTP 传输。 */
export type FetchResponseLike = {
  ok: boolean;
  status: number;
  statusText?: string;
  json(): Promise<unknown>;
};
export type FetchInitLike = { method: string; headers: Record<string, string>; body?: string };
export type FetchLike = (url: string, init: FetchInitLike) => Promise<FetchResponseLike>;

export type FetchTransportOptions = {
  baseUrl?: string;
  token?: string;
  fetchImpl?: FetchLike;
};

/** 显式注入的传输优先；否则以最小结构适配器包装宿主/浏览器的全局 fetch。 */
export function resolveFetch(fetchImpl?: FetchLike): FetchLike | undefined {
  if (fetchImpl) return fetchImpl;
  if (typeof globalThis.fetch !== "function") return undefined;
  return (url, init) => globalThis.fetch(url, { method: init.method, headers: init.headers, body: init.body });
}

export function createFetchTransport(options: FetchTransportOptions = {}): QualityTransport {
  const base = (options.baseUrl ?? "").replace(/\/+$/, "");
  const token = options.token ?? "";
  return {
    async request(path: string, init: QualityRequestInit = {}): Promise<unknown> {
      const method = init.method ?? "GET";
      const headers: Record<string, string> = {
        "content-type": "application/json",
        ...(token ? { authorization: `Bearer ${token}` } : {}),
        ...(init.headers ?? {}),
      };
      const fetchImpl = resolveFetch(options.fetchImpl);
      if (!fetchImpl) throw new QualityApiError("not_connected", "fetch is unavailable", 0);
      let response: FetchResponseLike;
      try {
        response = await fetchImpl(base + path, {
          method,
          headers,
          ...(init.body === undefined ? {} : { body: JSON.stringify(init.body) }),
        });
      } catch (cause) {
        if (cause instanceof QualityApiError) throw cause;
        throw new QualityApiError("network_error", errorText(cause), 0);
      }
      if (!response.ok) {
        let payload: unknown = null;
        try {
          payload = await response.json();
        } catch {
          payload = null;
        }
        throw parseErrorPayload(payload, response.status, response.statusText ?? "");
      }
      try {
        return await response.json();
      } catch (cause) {
        throw new QualityApiError("invalid_response", errorText(cause), response.status);
      }
    },
  };
}

export type QualityRequestHost = Pick<ObserverHost, "request">;

/** 嵌入 Observer：保持原路径，由 host.request 负责同源包装。 */
export function createHostTransport(host: QualityRequestHost): QualityTransport {
  return {
    async request(path: string, init: QualityRequestInit = {}): Promise<unknown> {
      const method = init.method ?? "GET";
      if (init.body === undefined) return host.request(path, method);
      return host.request(path, method, { body: init.body });
    },
  };
}

export function tasksPath(projectId: string | null, limit = 100): string {
  const query = new URLSearchParams({ limit: String(limit) });
  if (projectId) query.set("project_id", projectId);
  return `${QUALITY_API_PREFIX}/tasks?${query.toString()}`;
}

export function taskPath(checkId: string): string {
  return `${QUALITY_API_PREFIX}/tasks/${encodeURIComponent(checkId)}`;
}

export function taskActionPath(checkId: string, action: "start" | "cancel"): string {
  return `${taskPath(checkId)}/${action}`;
}

export function reportPath(checkId: string): string {
  return `${taskPath(checkId)}/report`;
}

/** 原 `pickVersion`：latest_version → is_latest → 排序后最大版本。 */
export function pickVersion(group: RawGroup): string {
  if (group.latest_version) return group.latest_version;
  const versions = group.versions ?? [];
  const latest = versions.find((item) => item.is_latest);
  if (latest?.version) return latest.version;
  return versions.map((item) => item.version ?? "").sort().at(-1) ?? "";
}

/** 原 `loadEndpoints` 归一化：只保留有 name 的 LLM 端点。 */
export function normalizeEndpoints(payload: RawEndpointsPayload | RawEndpointsPayload["endpoints"]): QualityEndpointOption[] {
  const raw = Array.isArray(payload) ? payload : payload?.endpoints;
  if (!Array.isArray(raw)) {
    throw new QualityApiError("invalid_response", "endpoints payload is missing `endpoints` array", 0);
  }
  return raw
    .filter((item) => typeof item.name === "string" && item.name.length > 0)
    .map((item) => ({
      id: item.id ?? item.name ?? "",
      name: item.name ?? "",
      modelName: item.model_name ?? "",
      providerName: item.provider_name ?? "",
      apiFormat: item.api_format ?? "",
    }));
}

/** 原 `loadSkills` 归一化：只保留至少一个 Skill 的能力包，identity 按 ns.name 规则补全。 */
export function normalizeSkills(payload: RawGroupsPayload | RawGroup[]): QualitySkillOption[] {
  const groups = Array.isArray(payload) ? payload : payload?.groups;
  if (!Array.isArray(groups)) {
    throw new QualityApiError("invalid_response", "ability catalog is missing `groups` array", 0);
  }
  const options: QualitySkillOption[] = [];
  for (const group of groups) {
    const version = pickVersion(group);
    const origin = group.versions?.find((item) => item.version === version)?.origin ?? "";
    const skills = group.skills ?? [];
    const namespace = group.namespace ?? "";
    const identity = namespace
      ? `${namespace}.${group.name ?? namespace}`
      : (group.full_name ?? "");
    for (const skill of skills) {
      options.push({
        ability: group.full_name ?? identity,
        identity,
        version,
        title: group.title ?? group.full_name ?? identity,
        skill,
        origin,
      });
    }
  }
  return options;
}

/** 原创建体：自动追加 `project_id`，null 字段保持 null。 */
export function createTaskBody(input: CreateQualityTaskInput, projectId: string | null): CreateQualityTaskBody {
  return { ...input, project_id: projectId };
}

export function createQualityApi(transport: QualityTransport) {
  async function request<T>(path: string, init?: QualityRequestInit): Promise<T> {
    try {
      return (await transport.request(path, init)) as T;
    } catch (cause) {
      throw toQualityApiError(cause);
    }
  }

  return {
    async getConfig(): Promise<RawConfigPayload> {
      const payload = await request<RawConfigPayload>(`${QUALITY_API_PREFIX}/config`);
      return { root: typeof payload?.root === "string" ? payload.root : "" };
    },
    async listTasks(projectId: string | null, limit = 100): Promise<QualityCheckSummaryView[]> {
      const payload = await request<RawTasksPayload>(tasksPath(projectId, limit));
      return Array.isArray(payload?.items) ? payload.items : [];
    },
    async getTask(checkId: string): Promise<QualityCheckStatusView> {
      return request<QualityCheckStatusView>(taskPath(checkId));
    },
    async createTask(input: CreateQualityTaskInput, projectId: string | null): Promise<{ check_id: string }> {
      const payload = await request<{ check_id?: string }>(`${QUALITY_API_PREFIX}/tasks`, {
        method: "POST",
        body: createTaskBody(input, projectId),
      });
      return { check_id: typeof payload?.check_id === "string" ? payload.check_id : "" };
    },
    async startTask(checkId: string): Promise<QualityCheckStatusView> {
      return request<QualityCheckStatusView>(taskActionPath(checkId, "start"), { method: "POST" });
    },
    async cancelTask(checkId: string): Promise<QualityCheckStatusView> {
      return request<QualityCheckStatusView>(taskActionPath(checkId, "cancel"), { method: "POST" });
    },
    async getReport(checkId: string): Promise<QualityCheckReportView> {
      return request<QualityCheckReportView>(reportPath(checkId));
    },
    async loadEndpoints(): Promise<QualityEndpointOption[]> {
      return normalizeEndpoints(await request<RawEndpointsPayload>(ENDPOINTS_PATH));
    },
    async loadSkills(): Promise<QualitySkillOption[]> {
      return normalizeSkills(await request<RawGroupsPayload>(SKILLS_PATH));
    },
  };
}

export type QualityApi = ReturnType<typeof createQualityApi>;
