// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

/**
 * 从原始单页组件抽出的纯状态推导：列表归一化、视图合并、筛选、分组与
 * 新建任务表单。组件只负责响应式容器与渲染，便于单测逐条对照原逻辑。
 */

import type { Translate } from "./messages.ts";
import type {
  AbilityCatalogItem,
  Catalog,
  CoreAbilityGroup,
  CreateTaskInput,
  EvolutionTask,
  EvolutionTaskSummary,
  EvolutionTaskView,
  ModelEndpoint,
  RunMode,
  TaskFilter,
  TrajectoryGroup,
  TrajectoryItem,
} from "./types.ts";
import { labelBadge, taskMatches, trajectoryMatches, statusLabel, statusColor } from "./format.ts";

export interface SelectionSummary {
  selectedItems: TrajectoryItem[];
  selectedProjectCount: number;
  selectedSelections: Array<{ project_id: string; session_id: string }>;
  canCreate: boolean;
  selectedAbilityName: string | null;
  endpoint: string | null;
}

/**
 * 把 Core 的能力包分组投影成进化任务选择项。
 * 只保留已安装的版本：内置与组件操作没有可交给进化流程修改的包文件。
 */
export function abilityCatalogItems(groups: CoreAbilityGroup[]): AbilityCatalogItem[] {
  const items: AbilityCatalogItem[] = [];
  for (const group of groups) {
    const installed = (group.versions ?? []).filter((version) => version.origin === "installed");
    const version = installed.find((item) => item.is_latest) ?? installed[installed.length - 1];
    if (!version) continue;
    const skills = version.skills ?? group.skills ?? [];
    const operations = version.operations ?? group.operations ?? [];
    items.push({
      full_name: group.full_name,
      version: version.version,
      title: group.title ?? undefined,
      member_count: version.member_count ?? skills.length + operations.length,
      skill_count: skills.length,
    });
  }
  return items;
}

export function normaliseSummary(item: EvolutionTaskSummary): EvolutionTask {
  return {
    task_id: item.task_id,
    status: item.status,
    error_code: item.error_code,
    ability: {
      full_name: item.ability?.full_name ?? undefined,
      version: item.ability?.version ?? undefined,
    },
    created_at: item.created_at,
    started_at: item.started_at,
    result_version: item.result_version,
    decision: item.decision,
    live: true,
  };
}

/** 原 `loadSelectedView` 就地回写摘要任务的那组字段。 */
export function mergeTaskWithView(task: EvolutionTask, detail: EvolutionTaskView): EvolutionTask {
  return {
    ...task,
    status: detail.task.status as EvolutionTask["status"],
    error_code: detail.task.error_code,
    ability: {
      full_name: detail.context.ability?.full_name ?? undefined,
      version: detail.context.ability?.version ?? undefined,
    },
    created_at: detail.task.created_at,
    started_at: detail.task.started_at,
    result_version: detail.task.result_version,
    decision: detail.stages.evaluation?.payload?.decision ?? null,
    live: true,
  };
}

/** 仅当视图属于列表里同一任务时回写；返回原数组或替换一个元素的新数组。 */
export function applyViewToTasks(
  tasks: EvolutionTask[],
  detail: EvolutionTaskView,
): EvolutionTask[] {
  const index = tasks.findIndex((item) => item.task_id === detail.task.task_id);
  if (index < 0) return tasks;
  const next = tasks.slice();
  const current = next[index];
  if (!current) return tasks;
  next[index] = mergeTaskWithView(current, detail);
  return next;
}

export function filterTasks(tasks: EvolutionTask[], filter: TaskFilter, search: string): EvolutionTask[] {
  return tasks.filter((task) => taskMatches(task, filter, search));
}

export function filterTrajectories(items: TrajectoryItem[], search: string): TrajectoryItem[] {
  return items.filter((item) => trajectoryMatches(item, search));
}

export function trajectoryKey(item: Pick<TrajectoryItem, "project_id" | "session_id">): string {
  return `${item.project_id}\u0000${item.session_id}`;
}

/** 保持首次出现顺序；同名项目在过滤后的结果里附加短 project id。 */
export function groupTrajectories(items: TrajectoryItem[]): TrajectoryGroup[] {
  const groups = new Map<string, TrajectoryItem[]>();
  for (const item of items) {
    const key = item.project_id || item.project_name || "unknown";
    const list = groups.get(key) ?? [];
    list.push(item);
    groups.set(key, list);
  }
  const nameCounts = new Map<string, number>();
  for (const members of groups.values()) {
    const name = members[0]?.project_name || members[0]?.project_id || "unknown";
    nameCounts.set(name, (nameCounts.get(name) ?? 0) + 1);
  }
  return [...groups.entries()].map(([projectId, members]) => {
    const name = members[0]?.project_name || projectId;
    return {
      projectId,
      name,
      label: (nameCounts.get(name) ?? 0) > 1 ? `${name} · ${projectId.slice(0, 8)}` : name,
      items: members,
    };
  });
}

/** 顶部“全选可见”：用当前搜索结果整体替换选择集，支持只选筛出的轨迹。 */
export function selectVisibleKeys(items: TrajectoryItem[]): Set<string> {
  return new Set(items.map((item) => trajectoryKey(item)));
}

export function toggleSessionKey(
  selected: ReadonlySet<string>,
  key: string,
): Set<string> {
  const next = new Set(selected);
  if (next.has(key)) next.delete(key);
  else next.add(key);
  return next;
}

export function selectionSummary(
  catalog: Catalog,
  selectedSessions: ReadonlySet<string>,
  selectedAbility: string | null,
  modelEndpoint: string,
  customModel: string,
): SelectionSummary {
  const selectedItems = catalog.trajectories.filter((item) =>
    selectedSessions.has(trajectoryKey(item)),
  );
  const selectedProjectCount = new Set(selectedItems.map((item) => item.project_id)).size;
  const selectedSelections = selectedItems.map((item) => ({
    project_id: item.project_id,
    session_id: item.session_id,
  }));
  const canCreate = selectedSessions.size > 0 && Boolean(selectedAbility);
  const customModelActive = modelEndpoint === "__custom";
  const endpoint = customModelActive ? customModel.trim() : modelEndpoint;
  return {
    selectedItems,
    selectedProjectCount,
    selectedSelections,
    canCreate,
    selectedAbilityName: selectedAbility || null,
    endpoint: endpoint || null,
  };
}

/** 打开新建弹窗时只加载一次目录；模型为空时回退原页的默认端点名。 */
export function resolveModelEndpoint(models: ModelEndpoint[], currentEndpoint: string): string {
  if (currentEndpoint) return currentEndpoint;
  return models[0]?.name || "glm-5.3";
}

export function createTaskInput(
  selection: SelectionSummary,
  taskId: string,
  runMode: RunMode,
): CreateTaskInput {
  return {
    selections: selection.selectedSelections,
    ability_full_name: selection.selectedAbilityName,
    model_endpoint: selection.endpoint,
    task_id: taskId.trim() || null,
    mode: runMode,
  };
}

export function taskIds(tasks: EvolutionTask[]): string[] {
  return tasks.map((task) => task.task_id);
}

export function nextSelectedAfterTasks(
  tasks: EvolutionTask[],
  selectedId: string | null,
): { selectedId: string | null; changed: boolean } {
  if (selectedId && tasks.some((task) => task.task_id === selectedId)) {
    return { selectedId, changed: false };
  }
  return { selectedId: tasks[0]?.task_id ?? null, changed: true };
}

export function isTerminalStatus(status: string): boolean {
  return status === "rejected" || status === "failed" || status === "done";
}

/** 将任务摘要/视图里的状态文本统一为 i18n 标签，供模板直接展示。 */
export function describeStatus(status: string, t: Translate): { label: string; color: string } {
  return { label: statusLabel(status, t), color: statusColor(status) };
}

export function reportBadge(status: string | null | undefined): string {
  return labelBadge(status);
}
