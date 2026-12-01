// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

import {
  type QualityCheckReportView,
  QualityCheckReportViewSchema,
  type QualityCheckStatusView,
  QualityCheckStatusViewSchema,
  type QualityCheckSummaryView,
  QualityCheckSummaryViewSchema,
} from "@ghrah/protocol";
import { useConnectionStore } from "@ghrah/observer-core";
import { computed, getCurrentInstance, onUnmounted, ref } from "vue";

export type QualityTask = QualityCheckSummaryView;

export type QualityEndpointOption = {
  id: string;
  name: string;
  modelName: string;
  providerName: string;
  apiFormat: string;
};

export type QualitySkillOption = {
  /** 展示用的 full_name（分组接口原样返回）。 */
  ability: string;
  /** 提交给后端的身份：namespace.name；identity 只有 namespace 时补成 ns.ns。 */
  identity: string;
  version: string;
  title: string;
  skill: string;
  origin: string;
};

export type CreateQualityTaskInput = {
  ability: string;
  ability_version: string;
  skill: string;
  model_endpoint: string | null;
  max_turns: number | null;
  max_tool_calls: number | null;
  auto_start: boolean;
};

const POLL_INTERVAL_MS = 1500;
const ACTIVE_STATES = new Set(["queued", "running"]);
const API_PREFIX = "/api/v1/quality";

function normaliseBase(value: string | null | undefined): string {
  return (value ?? "").replace(/\/$/, "");
}

/** Resolve the Observer HTTP base; `?api=` wins so a dev server can target any backend. */
export function resolveQualityApiBase(): string {
  const override = new URLSearchParams(window.location.search).get("api");
  if (override) return normaliseBase(override);
  try {
    return normaliseBase(useConnectionStore().httpBaseUrl);
  } catch {
    return "";
  }
}

export class QualityApiError extends Error {
  readonly code: string;
  readonly status: number;

  constructor(code: string, message: string, status: number) {
    super(message);
    this.name = "QualityApiError";
    this.code = code;
    this.status = status;
  }
}

/** 统一的 JSON 请求：带 token（若有）、把 `{code, detail}` 错误映射成异常。 */
export async function qualityRequest(path: string, init?: RequestInit): Promise<unknown> {
  const base = resolveQualityApiBase();
  if (!base) throw new QualityApiError("not_connected", "observer http base is unavailable", 0);
  let token: string | undefined;
  try {
    token = useConnectionStore().apiToken;
  } catch {
    token = undefined;
  }
  const response = await fetch(base + path, {
    headers: {
      "content-type": "application/json",
      ...(token ? { authorization: `Bearer ${token}` } : {}),
    },
    ...init,
  });
  if (!response.ok) {
    let code = `http_${response.status}`;
    let detail = response.statusText || `HTTP ${response.status}`;
    try {
      const payload = (await response.json()) as { detail?: unknown };
      const body = payload?.detail ?? payload;
      if (body && typeof body === "object") {
        const record = body as { code?: string; detail?: string };
        code = record.code ?? code;
        detail = record.detail ?? detail;
      } else if (typeof body === "string") {
        detail = body;
      }
    } catch {
      /* keep the status text */
    }
    throw new QualityApiError(code, detail, response.status);
  }
  return response.json();
}

type RawEndpoint = {
  id?: string;
  name?: string;
  model_name?: string;
  provider_name?: string;
  api_format?: string;
};

type RawGroupVersion = {
  version?: string;
  is_latest?: boolean;
  origin?: string;
  skills?: string[];
};

type RawGroup = {
  namespace?: string;
  name?: string | null;
  full_name?: string;
  title?: string;
  origin?: string;
  latest_version?: string | null;
  skills?: string[];
  versions?: RawGroupVersion[];
};

function pickVersion(group: RawGroup): string {
  if (group.latest_version) return group.latest_version;
  const versions = group.versions ?? [];
  const latest = versions.find((item) => item.is_latest);
  if (latest?.version) return latest.version;
  return (
    versions
      .map((item) => item.version ?? "")
      .sort()
      .at(-1) ?? ""
  );
}

export function useQualityCheck() {
  const root = ref("");
  const projectId = ref<string | null>(null);
  const tasks = ref<QualityTask[]>([]);
  const statuses = ref<Record<string, QualityCheckStatusView>>({});
  const reports = ref<Record<string, QualityCheckReportView>>({});
  const loading = ref(false);
  const error = ref<string | null>(null);
  let timer: ReturnType<typeof setInterval> | undefined;

  const connected = computed(() => resolveQualityApiBase().length > 0);
  const activeTasks = computed(() => tasks.value.filter((task) => ACTIVE_STATES.has(task.state)));

  async function loadConfig(): Promise<void> {
    const payload = (await qualityRequest(`${API_PREFIX}/config`)) as { root?: string };
    root.value = payload.root ?? "";
  }

  async function refresh(): Promise<void> {
    loading.value = true;
    try {
      const query = new URLSearchParams({ limit: "100" });
      if (projectId.value) query.set("project_id", projectId.value);
      const payload = (await qualityRequest(`${API_PREFIX}/tasks?${query.toString()}`)) as {
        items?: unknown[];
      };
      const items = Array.isArray(payload.items) ? payload.items : [];
      tasks.value = items.map((item) => QualityCheckSummaryViewSchema.parse(item));
      error.value = null;
    } catch (cause) {
      error.value = cause instanceof Error ? cause.message : String(cause);
    } finally {
      loading.value = false;
    }
  }

  /** 模型端点下拉：来自 agentconf；只取 llm 端点。 */
  async function loadEndpoints(): Promise<QualityEndpointOption[]> {
    const payload = (await qualityRequest("/api/v1/agentconf/endpoints")) as {
      endpoints?: RawEndpoint[];
    };
    return (payload.endpoints ?? [])
      .filter((item) => item.name)
      .map((item) => ({
        id: item.id ?? item.name ?? "",
        name: item.name ?? "",
        modelName: item.model_name ?? "",
        providerName: item.provider_name ?? "",
        apiFormat: item.api_format ?? "",
      }));
  }

  /** 能力包/技能：只保留至少有一个 Skill 的能力包，版本取最新。 */
  async function loadSkills(): Promise<QualitySkillOption[]> {
    const payload = (await qualityRequest("/api/v1/ability-package-groups")) as {
      groups?: RawGroup[];
    };
    const options: QualitySkillOption[] = [];
    for (const group of payload.groups ?? []) {
      const version = pickVersion(group);
      const origin = group.versions?.find((item) => item.version === version)?.origin ?? "";
      const skills = group.skills ?? [];
      // identity 只有 namespace 的包（如 skill-distiller）full_name 是一个词，
      // 磁盘布局仍是 <namespace>/<name>，这里补成 ns.ns 再交给后端。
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
    return options.filter((item) => item.ability && item.version && item.skill);
  }

  async function fetchStatus(checkId: string): Promise<QualityCheckStatusView | null> {
    try {
      const payload = await qualityRequest(`${API_PREFIX}/tasks/${encodeURIComponent(checkId)}`);
      const status = QualityCheckStatusViewSchema.parse(payload);
      statuses.value = { ...statuses.value, [checkId]: status };
      return status;
    } catch (cause) {
      error.value = cause instanceof Error ? cause.message : String(cause);
      return null;
    }
  }

  async function fetchReport(checkId: string): Promise<QualityCheckReportView | null> {
    try {
      const payload = await qualityRequest(
        `${API_PREFIX}/tasks/${encodeURIComponent(checkId)}/report`,
      );
      const report = QualityCheckReportViewSchema.parse(payload);
      reports.value = { ...reports.value, [checkId]: report };
      return report;
    } catch (cause) {
      error.value = cause instanceof Error ? cause.message : String(cause);
      return null;
    }
  }

  async function create(input: CreateQualityTaskInput): Promise<QualityTask | null> {
    try {
      const payload = (await qualityRequest(`${API_PREFIX}/tasks`, {
        method: "POST",
        body: JSON.stringify({ ...input, project_id: projectId.value }),
      })) as { check_id?: string };
      await refresh();
      const created = tasks.value.find((task) => task.check_id === payload.check_id);
      return created ?? null;
    } catch (cause) {
      error.value = cause instanceof Error ? cause.message : String(cause);
      return null;
    }
  }

  async function start(checkId: string): Promise<boolean> {
    try {
      const payload = await qualityRequest(
        `${API_PREFIX}/tasks/${encodeURIComponent(checkId)}/start`,
        { method: "POST" },
      );
      statuses.value = {
        ...statuses.value,
        [checkId]: QualityCheckStatusViewSchema.parse(payload),
      };
      await refresh();
      return true;
    } catch (cause) {
      error.value = cause instanceof Error ? cause.message : String(cause);
      return false;
    }
  }

  async function cancel(checkId: string): Promise<boolean> {
    try {
      const payload = await qualityRequest(
        `${API_PREFIX}/tasks/${encodeURIComponent(checkId)}/cancel`,
        { method: "POST" },
      );
      statuses.value = {
        ...statuses.value,
        [checkId]: QualityCheckStatusViewSchema.parse(payload),
      };
      await refresh();
      return true;
    } catch (cause) {
      error.value = cause instanceof Error ? cause.message : String(cause);
      return false;
    }
  }

  function stopPolling(): void {
    if (timer) clearInterval(timer);
    timer = undefined;
  }

  function startPolling(): void {
    if (timer) return;
    timer = setInterval(() => {
      void poll();
    }, POLL_INTERVAL_MS);
  }

  async function poll(): Promise<void> {
    const activeIds = activeTasks.value.map((task) => task.check_id);
    if (activeIds.length > 0) {
      await Promise.all(activeIds.map((checkId) => fetchStatus(checkId)));
      await refresh();
    }
    // A task may finish between two ticks; pick up the report even when nothing is active now.
    const missing = tasks.value.filter(
      (task) => task.state === "done" && !reports.value[task.check_id],
    );
    await Promise.all(missing.map((task) => fetchReport(task.check_id)));
    if (activeTasks.value.length === 0) stopPolling();
  }

  async function connect(nextProjectId: string | null = null): Promise<void> {
    if (projectId.value !== nextProjectId) {
      stopPolling();
      tasks.value = [];
      statuses.value = {};
      reports.value = {};
      projectId.value = nextProjectId;
    }
    await loadConfig();
    await refresh();
    if (activeTasks.value.length > 0) startPolling();
  }

  if (getCurrentInstance()) onUnmounted(stopPolling);

  return {
    root,
    projectId,
    tasks,
    statuses,
    reports,
    loading,
    error,
    connected,
    activeTasks,
    connect,
    refresh,
    loadEndpoints,
    loadSkills,
    fetchStatus,
    fetchReport,
    create,
    start,
    cancel,
    startPolling,
    stopPolling,
  };
}
