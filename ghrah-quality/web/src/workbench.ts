// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

/**
 * 项目级质检工作台控制器：从 origin `useQualityCheck.ts` + `quality-panel.vue`
 * 的 script 迁移。所有状态变更都来自真实 API；选择器目录加载在 catalog.ts、
 * 轮询在 polling.ts，选择器失败时只暴露真实错误并由对话框转入手工输入。
 */

import { computed, ref } from "vue";

import {
  createFetchTransport,
  createHostTransport,
  createQualityApi,
  errorText,
  resolveFetch,
  toQualityApiError,
  type FetchLike,
  type QualityApi,
  type QualityRequestHost,
  type QualityTransport,
} from "./api.ts";
import { createCatalog } from "./catalog.ts";
import { configuredLocale, resolveRuntimeConfig } from "./config.ts";
import { createTranslator, detectLocale, otherLocale, type Locale } from "./messages.ts";
import {
  ACTIVE_STATES,
  canCancelTask,
  canRetryTask,
  canStartTask,
  filterTasks,
  formatTime,
  selectEngineInfo,
  stateLabel,
} from "./model.ts";
import { createPolling, type QualityTimeoutHandle, type QualityTimerApi } from "./polling.ts";
import type {
  CreateQualityTaskInput,
  QualityBusyAction,
  QualityCheckReportView,
  QualityCheckStatusView,
  QualityCheckSummaryView,
  QualityFilter,
  QualityRuntimeConfig,
  QualityTask,
  QualityTranslator,
} from "./types.ts";

export type {
  QualityTimerApi,
  QualityTimerHandle,
  QualityTimeoutHandle,
} from "./polling.ts";

export type QualityWorkbenchOptions = {
  projectId?: string;
  projectName?: string;
  host?: QualityRequestHost;
  config?: QualityRuntimeConfig;
  locale?: string;
  timers?: QualityTimerApi;
  fetchImpl?: FetchLike;
};

const FLASH_TIMEOUT_MS = 4000;

function selectTransport(options: QualityWorkbenchOptions, config: QualityRuntimeConfig): QualityTransport {
  if (typeof config.apiBaseUrl === "string") {
    return createFetchTransport({ baseUrl: config.apiBaseUrl, token: config.apiToken, fetchImpl: options.fetchImpl });
  }
  if (options.host) return createHostTransport(options.host);
  return createFetchTransport({ baseUrl: "", token: config.apiToken, fetchImpl: options.fetchImpl });
}

export function createWorkbench(options: QualityWorkbenchOptions = {}) {
  const config = resolveRuntimeConfig(options.config);
  const isBrowser = typeof window !== "undefined";
  const connected = Boolean(options.host) || typeof config.apiBaseUrl === "string" || isBrowser;
  const timers = options.timers ?? {};
  const setTimeoutFn =
    timers.setTimeout ?? ((callback: () => void, ms: number) => setTimeout(callback, ms));
  const clearTimeoutFn =
    timers.clearTimeout ?? ((handle: QualityTimeoutHandle) => clearTimeout(handle));
  const fetchImpl = resolveFetch(options.fetchImpl);
  const transport = selectTransport(options, config);
  const api: QualityApi = createQualityApi(transport);

  const projectId = ref<string | null>(options.projectId || null);
  const root = ref("");
  const tasks = ref<QualityTask[]>([]);
  const statuses = ref<Record<string, QualityCheckStatusView>>({});
  const reports = ref<Record<string, QualityCheckReportView>>({});
  const loading = ref(false);
  const error = ref<string | null>(null);
  const selectedId = ref<string | null>(null);
  const filter = ref<QualityFilter>("all");
  const dialogOpen = ref(false);
  const submitting = ref(false);
  const flash = ref("");
  const busyAction = ref<QualityBusyAction>("");
  const locale = ref<Locale>(detectLocale(configuredLocale(config, options.locale)));
  let flashTimer: QualityTimeoutHandle | undefined;

  const projectName = computed(() => options.projectName || projectId.value || "");
  const activeTasks = computed(() => tasks.value.filter((task) => ACTIVE_STATES.has(task.state)));
  const filteredTasks = computed(() => filterTasks(tasks.value, filter.value));
  const selectedTask = computed<QualityCheckSummaryView | null>(
    () => tasks.value.find((task) => task.check_id === selectedId.value) ?? null,
  );
  const selectedStatus = computed<QualityCheckStatusView | undefined>(() =>
    selectedId.value ? statuses.value[selectedId.value] : undefined,
  );
  const selectedReport = computed<QualityCheckReportView | undefined>(() =>
    selectedId.value ? reports.value[selectedId.value] : undefined,
  );
  const canStart = computed(() => canStartTask(selectedTask.value));
  const canRetry = computed(() => canRetryTask(selectedTask.value));
  const canCancel = computed(() => canCancelTask(selectedTask.value));
  const engineInfo = computed(() => selectEngineInfo(selectedStatus.value, selectedReport.value));
  const counts = computed(() => ({ visible: filteredTasks.value.length, total: tasks.value.length }));

  const { refresh, fetchStatus, fetchReport, poll, startPolling, stopPolling } = createPolling({
    api,
    timers,
    projectId,
    tasks,
    statuses,
    reports,
    loading,
    error,
    activeTasks,
  });
  const { endpoints, skills, endpointsError, skillsError, optionsLoading, loadCatalog } = createCatalog(
    config,
    api,
    fetchImpl,
  );

  const t: QualityTranslator = createTranslator(() => locale.value);
  const stateLabelFn = (state: QualityCheckSummaryView["state"]): string => stateLabel(t, state);

  async function loadConfig(): Promise<void> {
    const payload = await api.getConfig();
    root.value = payload.root ?? "";
  }

  async function create(input: CreateQualityTaskInput): Promise<QualityTask | null> {
    try {
      const payload = await api.createTask(input, projectId.value);
      await refresh();
      return tasks.value.find((task) => task.check_id === payload.check_id) ?? null;
    } catch (cause) {
      error.value = errorText(cause);
      return null;
    }
  }

  async function start(checkId: string): Promise<boolean> {
    try {
      const status = await api.startTask(checkId);
      statuses.value = { ...statuses.value, [checkId]: status };
      await refresh();
      return true;
    } catch (cause) {
      error.value = errorText(cause);
      return false;
    }
  }

  async function cancel(checkId: string): Promise<boolean> {
    try {
      const status = await api.cancelTask(checkId);
      statuses.value = { ...statuses.value, [checkId]: status };
      await refresh();
      return true;
    } catch (cause) {
      error.value = errorText(cause);
      return false;
    }
  }

  async function connect(nextProjectId: string | null = null): Promise<void> {
    if (projectId.value !== nextProjectId) {
      stopPolling();
      tasks.value = [];
      statuses.value = {};
      reports.value = {};
      projectId.value = nextProjectId;
    }
    try {
      await loadConfig();
    } catch (cause) {
      error.value = errorText(cause);
      return;
    }
    await refresh();
  }

  async function ensureReport(checkId: string): Promise<void> {
    const task = tasks.value.find((item) => item.check_id === checkId);
    if (task?.state === "done" && !reports.value[checkId]) await fetchReport(checkId);
  }

  async function selectTask(checkId: string): Promise<void> {
    selectedId.value = checkId;
    await ensureReport(checkId);
  }

  async function loadProject(nextProjectId: string | null = options.projectId ?? null): Promise<void> {
    selectedId.value = null;
    if (!nextProjectId) {
      projectId.value = null;
      return;
    }
    await connect(nextProjectId);
    selectedId.value = tasks.value[0]?.check_id ?? null;
    if (selectedId.value) await ensureReport(selectedId.value);
  }

  function clearFlashTimer(): void {
    if (flashTimer !== undefined) clearTimeoutFn(flashTimer);
    flashTimer = undefined;
  }

  function showFlash(message: string): void {
    flash.value = message;
    clearFlashTimer();
    flashTimer = setTimeoutFn(() => {
      flash.value = "";
      flashTimer = undefined;
    }, FLASH_TIMEOUT_MS);
  }

  function optimisticQueued(checkId: string): void {
    tasks.value = tasks.value.map((task) =>
      task.check_id === checkId ? { ...task, state: "queued" } : task,
    );
    const current = statuses.value[checkId];
    if (current) {
      statuses.value = {
        ...statuses.value,
        [checkId]: { ...current, state: "queued" },
      };
    }
  }

  async function runAction(kind: "start" | "retry"): Promise<void> {
    if (!selectedId.value || busyAction.value) return;
    const checkId = selectedId.value;
    busyAction.value = kind;
    optimisticQueued(checkId);
    showFlash(t(kind === "start" ? "quality.flash.starting" : "quality.flash.retrying", { id: checkId }));
    const ok = await start(checkId);
    busyAction.value = "";
    if (ok) {
      startPolling();
      showFlash(t(kind === "start" ? "quality.flash.started" : "quality.flash.retried", { id: checkId }));
    } else {
      // 失败后回读真实状态，但保留启动/重试失败的原因，不能让 refresh 清掉错误提示。
      const failure = error.value;
      clearFlashTimer();
      flash.value = "";
      await refresh();
      if (failure) error.value = failure;
    }
  }

  function startSelected(): Promise<void> {
    return runAction("start");
  }

  function retrySelected(): Promise<void> {
    return runAction("retry");
  }

  async function cancelSelected(): Promise<void> {
    if (!selectedId.value) return;
    const checkId = selectedId.value;
    const ok = await cancel(checkId);
    if (ok) {
      if (activeTasks.value.length > 0) startPolling();
      else stopPolling();
      showFlash(t("quality.flash.cancelled", { id: checkId }));
    }
  }

  async function openCreate(): Promise<void> {
    dialogOpen.value = true;
    if (
      endpoints.value.length > 0 &&
      skills.value.length > 0 &&
      !endpointsError.value &&
      !skillsError.value
    ) {
      return;
    }
    await loadCatalog();
  }

  async function submitCreate(input: CreateQualityTaskInput): Promise<void> {
    if (submitting.value) return;
    submitting.value = true;
    const created = await create(input);
    submitting.value = false;
    if (!created) return;
    dialogOpen.value = false;
    selectedId.value = created.check_id;
    filter.value = "all";
    showFlash(t("quality.flash.created", { id: created.check_id, state: stateLabelFn(created.state) }));
    if (created.state !== "pending") startPolling();
  }

  function closeDialog(): void {
    dialogOpen.value = false;
  }

  function toggleLocale(): void {
    locale.value = otherLocale(locale.value);
  }

  function dispose(): void {
    stopPolling();
    clearFlashTimer();
  }

  return {
    api,
    projectId,
    projectName,
    root,
    tasks,
    statuses,
    reports,
    loading,
    error,
    connected,
    activeTasks,
    filteredTasks,
    selectedId,
    selectedTask,
    selectedStatus,
    selectedReport,
    canStart,
    canRetry,
    canCancel,
    engineInfo,
    counts,
    filter,
    dialogOpen,
    optionsLoading,
    submitting,
    endpoints,
    skills,
    endpointsError,
    skillsError,
    flash,
    busyAction,
    locale,
    t,
    formatTime,
    verdictLabel: (verdict: string | null | undefined): string =>
      verdict ? t(`quality.verdict.${verdict}`) : "",
    stateLabel: stateLabelFn,
    loadProject,
    selectTask,
    ensureReport,
    refresh,
    fetchStatus,
    fetchReport,
    create,
    start,
    cancel,
    poll,
    startPolling,
    stopPolling,
    loadCatalog,
    openCreate,
    closeDialog,
    submitCreate,
    startSelected,
    retrySelected,
    cancelSelected,
    showFlash,
    toggleLocale,
    dispose,
    toQualityApiError,
  };
}

export type QualityWorkbench = ReturnType<typeof createWorkbench>;
