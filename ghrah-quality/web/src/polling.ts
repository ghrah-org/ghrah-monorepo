// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

/**
 * 状态读取与轮询控制器：从 origin `useQualityCheck.ts` 的 load / fetchStatus /
 * fetchReport / poll 迁移。所有数据来自真实 `/api/v1/quality` 响应；定时器可注入，
 * 便于测试手工推进，也保证浏览器端只在存在 active 任务时轮询。
 */

import type { ComputedRef, Ref } from "vue";

import { POLL_INTERVAL_MS, errorText, type QualityApi } from "./api.ts";
import type {
  QualityCheckReportView,
  QualityCheckStatusView,
  QualityTask,
} from "./types.ts";

export type QualityTimerHandle = ReturnType<typeof setInterval>;
export type QualityTimeoutHandle = ReturnType<typeof setTimeout>;

export type QualityTimerApi = {
  setInterval?: (callback: () => void, ms: number) => QualityTimerHandle;
  clearInterval?: (handle: QualityTimerHandle) => void;
  setTimeout?: (callback: () => void, ms: number) => QualityTimeoutHandle;
  clearTimeout?: (handle: QualityTimeoutHandle) => void;
};

export type PollingOptions = {
  api: QualityApi;
  timers: QualityTimerApi;
  projectId: Ref<string | null>;
  tasks: Ref<QualityTask[]>;
  statuses: Ref<Record<string, QualityCheckStatusView>>;
  reports: Ref<Record<string, QualityCheckReportView>>;
  loading: Ref<boolean>;
  error: Ref<string | null>;
  activeTasks: ComputedRef<QualityTask[]>;
};

export function createPolling(options: PollingOptions) {
  const { api, timers, projectId, tasks, statuses, reports, loading, error, activeTasks } = options;
  const setIntervalFn =
    timers.setInterval ?? ((callback: () => void, ms: number) => setInterval(callback, ms));
  const clearIntervalFn =
    timers.clearInterval ?? ((handle: QualityTimerHandle) => clearInterval(handle));
  let timer: QualityTimerHandle | undefined;

  function stopPolling(): void {
    if (timer !== undefined) clearIntervalFn(timer);
    timer = undefined;
  }

  function startPolling(): void {
    if (timer !== undefined) return;
    timer = setIntervalFn(() => {
      void poll();
    }, POLL_INTERVAL_MS);
  }

  function syncPolling(): void {
    if (activeTasks.value.length > 0) startPolling();
    else stopPolling();
  }

  async function refresh(): Promise<void> {
    loading.value = true;
    try {
      tasks.value = await api.listTasks(projectId.value, 100);
      error.value = null;
    } catch (cause) {
      error.value = errorText(cause);
    } finally {
      loading.value = false;
    }
    syncPolling();
  }

  async function fetchStatus(checkId: string): Promise<QualityCheckStatusView | null> {
    try {
      const status = await api.getTask(checkId);
      statuses.value = { ...statuses.value, [checkId]: status };
      return status;
    } catch (cause) {
      error.value = errorText(cause);
      return null;
    }
  }

  async function fetchReport(checkId: string): Promise<QualityCheckReportView | null> {
    try {
      const report = await api.getReport(checkId);
      reports.value = { ...reports.value, [checkId]: report };
      return report;
    } catch (cause) {
      error.value = errorText(cause);
      return null;
    }
  }

  async function poll(): Promise<void> {
    const activeIds = activeTasks.value.map((task) => task.check_id);
    if (activeIds.length > 0) {
      const results = await Promise.all(activeIds.map((checkId) => fetchStatus(checkId)));
      const statusFailed = results.some((result) => result === null);
      const statusError = error.value;
      await refresh();
      // 单个任务状态读取失败时，随后成功的列表刷新不应把真实错误静默清掉。
      if (statusFailed && statusError && !error.value) error.value = statusError;
    }
    // 任务可能恰好在两次 tick 之间完成：即使当前没有 active 任务，也要补拉报告。
    const missing = tasks.value.filter((task) => task.state === "done" && !reports.value[task.check_id]);
    await Promise.all(missing.map((task) => fetchReport(task.check_id)));
    if (activeTasks.value.length === 0) stopPolling();
  }

  return { refresh, fetchStatus, fetchReport, poll, startPolling, stopPolling, syncPolling };
}

export type PollingController = ReturnType<typeof createPolling>;
