// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

/**
 * 原始 `evolution.vue` / `EvolutionTaskView.vue` 的纯展示辅助函数。
 * 保持每个分支、单位、小数位与省略号一致，便于用单测锁定视觉文本。
 */

import type { Translate } from "./messages.ts";
import type { TaskFilter, TaskReport } from "./types.ts";

export const ACTIVE_STATUSES: ReadonlySet<string> = new Set([
  "queued",
  "ingesting",
  "analyzing",
  "running",
  "aggregating",
  "evaluating",
]);

export const SIDEBAR_FILTERS: readonly TaskFilter[] = ["all", "running", "rejected", "done"];

const STATUS_COLORS: Readonly<Record<string, string>> = {
  created: "created",
  queued: "running",
  ingesting: "ingesting",
  analyzing: "analyzing",
  running: "running",
  aggregating: "running",
  evaluating: "running",
  rejected: "rejected",
  failed: "failed",
  done: "done",
};

export function statusColor(status: string): string {
  return STATUS_COLORS[status] ?? "created";
}

export function statusLabel(status: string, t: Translate): string {
  return t(`evolution.status.${status}`);
}

/** 列表任务命中：状态筛选与 id/能力名搜索同时满足。 */
export function taskMatches(
  task: { task_id: string; status: string; ability?: { full_name?: string | null } },
  filter: TaskFilter,
  search: string,
): boolean {
  const statusHit =
    filter === "all" ||
    (filter === "running" && ACTIVE_STATUSES.has(task.status)) ||
    (filter === "rejected" && task.status === "rejected") ||
    (filter === "done" && task.status === "done");
  const query = search.trim().toLowerCase();
  const text = `${task.task_id} ${task.ability?.full_name || ""}`.toLowerCase();
  return statusHit && (!query || text.includes(query));
}

/** 原始模板过滤器：轨迹搜索覆盖标题、项目名/id 与全部能力名。 */
export function trajectoryMatches(
  item: {
    title?: string | null;
    project_name?: string | null;
    project_id?: string | null;
    ability_names?: readonly string[] | null;
  },
  search: string,
): boolean {
  const query = search.trim().toLowerCase();
  if (!query) return true;
  const text = [item.title, item.project_name, item.project_id, ...(item.ability_names || [])]
    .join(" ")
    .toLowerCase();
  return text.includes(query);
}

/** 非法日期保留原字符串；空值显示长破折号。 */
function parseDate(iso: string | null | undefined): Date | string | null {
  if (!iso) return null;
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? iso : date;
}

export function shortTime(iso?: string | null, locale?: string): string {
  const parsed = parseDate(iso);
  if (parsed === null) return "—";
  if (typeof parsed === "string") return parsed;
  return new Intl.DateTimeFormat(locale, {
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).format(parsed);
}

export function shortDateTime(iso?: string | null, locale?: string): string {
  const parsed = parseDate(iso);
  if (parsed === null) return "—";
  if (typeof parsed === "string") return parsed;
  return new Intl.DateTimeFormat(locale, {
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).format(parsed);
}

export function fmtTime(iso?: string | null, locale?: string): string {
  const parsed = parseDate(iso);
  if (parsed === null) return "—";
  if (typeof parsed === "string") return parsed;
  return new Intl.DateTimeFormat(locale, {
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).format(parsed);
}

/** 与原始任务视图一致：null/undefined 为破折号，0 显示 0ms。 */
export function fmtDuration(ms: number | null | undefined): string {
  if (ms === null || ms === undefined) return "—";
  const total = Math.max(0, Math.round(ms));
  if (total < 1000) return `${total}ms`;
  const seconds = Math.floor(total / 1000);
  if (seconds < 60) return `${seconds}s`;
  const minutes = Math.floor(seconds / 60);
  return `${minutes}m ${seconds % 60}s`;
}

/** 两档单位、原样小数位（B 整数、KB 一位、MB 两位）。 */
export function fmtBytes(bytes: number | null | undefined): string {
  if (bytes === null || bytes === undefined) return "—";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(2)} MB`;
}

export function shortHash(value?: string | null): string {
  if (!value) return "—";
  return value.length > 18 ? `${value.slice(0, 18)}…` : value;
}

export function labelBadge(status?: string | null): string {
  if (status === "pass") return "done";
  if (status === "fail") return "danger";
  return "warn";
}

export function statusClass(status: string): string {
  if (status === "failed" || status === "rejected") return "danger";
  if (ACTIVE_STATUSES.has(status)) return "active";
  if (status === "done") return "done";
  return "";
}

export function decisionClass(value: string | null): string {
  if (value === "adopt") return "done";
  if (value === "reject") return "danger";
  return "warn";
}

/**
 * 原始证据渲染：字符串 trim；数组优先 title/content 与 evidence_turns，
 * 空正文退回 JSON；对象 JSON.stringify；数组项以 `; ` 连接。
 */
export function evidenceText(value: unknown): string {
  if (value === null || value === undefined) return "—";
  if (typeof value === "string") return value.trim() || "—";
  if (Array.isArray(value)) {
    const parts = value.map((item: unknown): string => {
      if (typeof item === "string") return item;
      if (item && typeof item === "object") {
        const record = item as Record<string, unknown>;
        const title = typeof record.title === "string" ? record.title : "";
        const content = typeof record.content === "string" ? record.content : "";
        const turns = Array.isArray(record.evidence_turns) ? record.evidence_turns.join(",") : "";
        const body = [title, content].filter(Boolean).join(": ");
        return `${body}${turns ? ` (turns ${turns})` : ""}` || JSON.stringify(item);
      }
      return String(item);
    });
    return parts.filter(Boolean).join("; ") || "—";
  }
  if (typeof value === "object") return JSON.stringify(value);
  return String(value);
}

export function hasEvidence(value: unknown): boolean {
  return evidenceText(value) !== "—";
}

export function evidenceOr(value: unknown, fallback: unknown): unknown {
  const array = Array.isArray(value) ? value : null;
  return array && array.length ? value : fallback;
}

/** fetch/宿主 request 异常都可能不是 Error；保留原页两种字符串化分支。 */
export function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

export function errorString(error: unknown): string {
  return String(error);
}

/** 原始报告复制/导出只关心 JSON；null report 用空对象，字段顺序不变。 */
export function reportJson(report: TaskReport | null | undefined): string {
  return JSON.stringify(report || {}, null, 2);
}

export function taskExportName(taskId: string): string {
  return `${taskId}-report.json`;
}

/**
 * 原页在侧栏底部展示 API 基址；宿主只暴露订阅地址（同源 `/observer/events`）。
 * 从中取同源 origin 作为展示值；无法解析时原样显示，保持信息诚实。
 */
export function connectionOrigin(url: string, baseHref = "http://localhost/"): string {
  if (!url) return "";
  try {
    const parsed = new URL(url, baseHref);
    return parsed.origin === "null" ? url : parsed.origin;
  } catch {
    return url;
  }
}
