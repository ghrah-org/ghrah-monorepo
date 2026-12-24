// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

/** 面板纯逻辑：过滤、状态判定、时间格式、阶段 stepper 节点。 */

import type {
  QualityCheckReportView,
  QualityCheckState,
  QualityCheckStatusView,
  QualityCheckSummaryView,
  QualityEngineInfoView,
  QualityEngineProgressView,
  QualityFilter,
  QualityTranslator,
} from "./types.ts";

export const FILTERS: readonly QualityFilter[] = ["all", "pending", "active", "done", "abnormal"] as const;
export const ACTIVE_STATES: ReadonlySet<QualityCheckState> = new Set(["queued", "running"]);
export const ABNORMAL_STATES: ReadonlySet<QualityCheckState> = new Set([
  "failed",
  "cancelled",
  "interrupted",
  "stale",
]);

export function filterTasks(tasks: readonly QualityCheckSummaryView[], filter: QualityFilter): QualityCheckSummaryView[] {
  if (filter === "pending") return tasks.filter((task) => task.state === "pending");
  if (filter === "active") return tasks.filter((task) => ACTIVE_STATES.has(task.state));
  if (filter === "done") return tasks.filter((task) => task.state === "done");
  if (filter === "abnormal") return tasks.filter((task) => ABNORMAL_STATES.has(task.state));
  return [...tasks];
}

export function canStartTask(task: QualityCheckSummaryView | null): boolean {
  return task?.state === "pending" || task?.state === "interrupted";
}

export function canRetryTask(task: QualityCheckSummaryView | null): boolean {
  return task?.state === "failed";
}

export function canCancelTask(task: QualityCheckSummaryView | null): boolean {
  const state = task?.state;
  return state === "pending" || state === "queued" || state === "running";
}

/** 引擎信息：优先 status.engine（仅当有 model），否则 report.engine。 */
export function selectEngineInfo(
  status: QualityCheckStatusView | undefined,
  report: QualityCheckReportView | undefined,
): QualityEngineProgressView | QualityEngineInfoView | null {
  const fromStatus = status?.engine;
  if (fromStatus?.model) return fromStatus;
  return report?.engine ?? null;
}

export function formatTime(value: string | null | undefined): string {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "—" : date.toLocaleString();
}

export function formatShortTime(value: string | null | undefined): string {
  return formatTime(value).slice(11);
}

export function stateLabel(t: QualityTranslator, state: QualityCheckState): string {
  return t(`quality.state.${state}`);
}

export function verdictLabel(t: QualityTranslator, verdict: string | null | undefined): string {
  return verdict ? t(`quality.verdict.${verdict}`) : "";
}

export const STAGES = ["create", "facts", "agent", "verify", "persist", "verdict"] as const;
export const TOTAL_ITEMS = 6;

export type StageKey = (typeof STAGES)[number];
export type NodeState = "idle" | "done" | "active" | "waiting" | "failed" | "interrupted";

export type StageNode = {
  key: StageKey;
  order: number;
  state: NodeState;
  note: string;
  glyph: string;
};

/** 原 `quality-stage-stepper.vue` 的 nodes 计算：状态 → 六个阶段节点。 */
export function buildStageNodes(
  task: QualityCheckSummaryView,
  status: QualityCheckStatusView | undefined,
  t: QualityTranslator,
): StageNode[] {
  const list: StageNode[] = STAGES.map((key, index) => ({
    key,
    order: index + 1,
    state: "idle",
    note: t(`quality.stageSub.${key}`),
    glyph: String(index + 1),
  }));
  const node = (index: number): StageNode => {
    const found = list[index];
    if (!found) throw new RangeError(`stage index out of range: ${index}`);
    return found;
  };
  const markDone = (until: number): void => {
    for (let index = 0; index < until && index < list.length; index += 1) {
      const item = node(index);
      item.state = "done";
      item.glyph = "✓";
    }
  };
  const itemsDone = status?.progress?.items_done ?? 0;

  if (task.state === "pending") {
    markDone(2);
    node(2).state = "waiting";
    node(2).note = t("quality.note.waitStart");
  } else if (task.state === "queued") {
    markDone(2);
    node(2).state = "active";
    node(2).note = t("quality.note.queued");
  } else if (task.state === "running") {
    markDone(2);
    node(2).state = "active";
    node(2).note = `${itemsDone}/${TOTAL_ITEMS}`;
  } else if (task.state === "done") {
    markDone(6);
    const rejected = status?.error?.code === "rejected" || task.verdict === "reject";
    const verdict = node(5);
    verdict.state = rejected ? "failed" : "done";
    verdict.glyph = rejected ? "✕" : "✓";
    verdict.note = task.verdict ? t(`quality.verdict.${task.verdict}`) : t("quality.note.done");
  } else if (task.state === "failed") {
    markDone(2);
    const agent = node(2);
    agent.state = "failed";
    agent.glyph = "✕";
    agent.note = status?.error?.code ?? t("quality.state.failed");
  } else if (task.state === "interrupted") {
    markDone(2);
    const agent = node(2);
    agent.state = "interrupted";
    agent.glyph = "!";
    agent.note = t("quality.note.interrupted");
  } else {
    markDone(2);
    node(2).note = t("quality.note.stale");
  }
  return list;
}

/** 对应原组件的 currentNote（原模板未直接使用，保留给宿主/测试）。 */
export function stageCurrentNote(
  task: QualityCheckSummaryView,
  status: QualityCheckStatusView | undefined,
  t: QualityTranslator,
): string {
  if (task.state === "running") return status?.progress?.current || t("quality.note.running");
  if (task.state === "queued") return t("quality.note.queued");
  if (task.state === "pending") return t("quality.note.waitStart");
  if (task.state === "done") return t("quality.note.done");
  if (task.state === "failed") return status?.error?.detail ?? t("quality.state.failed");
  if (task.state === "interrupted") return t("quality.note.interrupted");
  return t("quality.note.stale");
}

export function stageItemsLabel(task: QualityCheckSummaryView, status: QualityCheckStatusView | undefined): string {
  const done = task.state === "done" ? TOTAL_ITEMS : (status?.progress?.items_done ?? 0);
  return `${done}/${TOTAL_ITEMS}`;
}
