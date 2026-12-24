// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

/**
 * 任务详情视图的纯派生逻辑：阶段指标、完成度、标签页计数、原始数据选择器。
 * 原始 EvolutionTaskView.vue 中这些 computed/函数混在组件里，抽取后便于验证。
 */

import type { Translate } from "./messages.ts";
import type {
  AggregateMember,
  AggregatePayload,
  AnalysisPayload,
  EvaluationPayload,
  EvolutionStageName,
  EvolutionStagePayloads,
  EvolutionStages,
  EvolutionTaskView,
  GoalReport,
  IngestPayload,
  PoolInfo,
  SynthesisPayload,
} from "./types.ts";

export type StageName = EvolutionStageName;
export type TabName = "overview" | StageName | "report";

export interface TabItem {
  id: TabName;
  label: string;
  count: number | null;
}

export interface DetailTotals {
  trajectories: number;
  included: number;
  evolvable: number;
  records: number;
  rejected: number;
  clusters: number;
  patches: number;
  pass: number;
  fail: number;
  unknown: number;
}

export interface StageProgress {
  done: number;
  total: number;
  percent: number;
}

export interface RawOption {
  value: string;
  label: string;
}

export const DETAIL_STAGE_NAMES: readonly StageName[] = [
  "ingest",
  "analysis",
  "synthesis",
  "aggregate",
  "evaluation",
];

/** 原 totals computed：优先阶段 summary，缺失时回退到成员数组长度求和。 */
export function computeTotals(
  ingest: IngestPayload,
  goalReport: GoalReport,
  pool: PoolInfo,
  analysis: AnalysisPayload,
  synthesis: SynthesisPayload,
): DetailTotals {
  const labels = ingest.labels || {};
  const values = Object.values(labels);
  const synthesisMembers = synthesis.members || [];
  return {
    trajectories: Number(goalReport.total || pool.count || 0),
    included: Number(goalReport.included_count || goalReport.included || 0),
    evolvable: Number(ingest.participation?.summary?.evolvable || 0),
    records: Number(analysis.summary?.records || 0),
    rejected: Number(analysis.summary?.rejected || 0),
    clusters: Number(
      synthesis.summary?.clusters ||
        synthesisMembers.reduce((sum, member) => sum + (member.clusters || []).length, 0),
    ),
    patches: Number(
      synthesis.summary?.patches ||
        synthesisMembers.reduce((sum, member) => sum + (member.applied || []).length, 0),
    ),
    pass: values.filter((item) => item?.status === "pass").length,
    fail: values.filter((item) => item?.status === "fail").length,
    unknown: values.filter((item) => item?.status === "unknown").length,
  };
}

/** 进度条按“已产生阶段记录 / stage_order 总数”四舍五入。 */
export function stageProgress(
  stageList: readonly StageName[],
  stages: EvolutionStages,
): StageProgress {
  const done = stageList.filter((name) => Boolean(stages[name])).length;
  return {
    done,
    total: stageList.length,
    percent: stageList.length ? Math.round((done / stageList.length) * 100) : 0,
  };
}

export function metricFor(
  name: StageName,
  totals: DetailTotals,
  baseVersion: string,
  newVersion: string,
  decision: string | null,
  t: Translate,
): string {
  if (name === "ingest") return `${totals.trajectories} ${t("evolution.detail.units.traj")}`;
  if (name === "analysis") return `${totals.records} ${t("evolution.detail.units.records")}`;
  if (name === "synthesis") return `${totals.patches} ${t("evolution.detail.units.patches")}`;
  if (name === "aggregate") return `${baseVersion || "—"} → ${newVersion || "—"}`;
  return t(`evolution.detail.decisions.${decision || "pending"}`);
}

export function stageStatus(stages: EvolutionStages, name: StageName): string {
  return stages[name]?.status || "pending";
}

export function stageClass(stages: EvolutionStages, name: StageName): string {
  const status = stageStatus(stages, name);
  if (status === "failed") return "danger";
  if (status === "running") return "active";
  if (stages[name]) return "done";
  return "";
}

export function stageDoneCount(
  stageList: readonly StageName[],
  stages: EvolutionStages,
): number {
  return stageList.filter((name) => Boolean(stages[name])).length;
}

/** 标签页：ingest 取目标记录数、analysis/synthesis 取汇总计数、aggregate 取成员数。 */
export function buildTabs(
  goalRecordCount: number,
  totals: Pick<DetailTotals, "records" | "patches">,
  aggregateMembers: readonly AggregateMember[],
  decision: string | null,
  t: Translate,
): TabItem[] {
  return [
    { id: "overview", label: t("evolution.detail.tabs.overview"), count: null },
    {
      id: "ingest",
      label: t("evolution.detail.tabs.ingest"),
      count: goalRecordCount,
    },
    {
      id: "analysis",
      label: t("evolution.detail.tabs.analysis"),
      count: totals.records,
    },
    {
      id: "synthesis",
      label: t("evolution.detail.tabs.synthesis"),
      count: totals.patches,
    },
    {
      id: "aggregate",
      label: t("evolution.detail.tabs.aggregate"),
      count: aggregateMembers.length,
    },
    {
      id: "evaluation",
      label: t("evolution.detail.tabs.evaluation"),
      count: decision ? 1 : null,
    },
    { id: "report", label: t("evolution.detail.tabs.report"), count: null },
  ];
}

/**
 * 分析/合成两个标签页共用同一个 memberKey：找不到时回退到第一个成员，
 * 空列表时为 null；切换成员不会重置另一个标签页的选择（与原页一致）。
 */
export function pickMember<T extends { member_key: string }>(
  members: readonly T[],
  key: string,
): T | null {
  if (!members.length) return null;
  return members.find((item) => item.member_key === key) || members[0] || null;
}

/** 原始 JSON 弹窗的数据源：full=整份视图，context=仅上下文与元数据。 */
export function rawPayload(view: EvolutionTaskView, rawStage: string): unknown {
  if (rawStage === "full") return view;
  if (rawStage === "context") {
    return { context: view.context, context_meta: view.context_meta };
  }
  if (rawStage === "report") return view.report;
  return view.stages[rawStage as StageName]?.payload;
}

export function rawTextFor(view: EvolutionTaskView, rawStage: string): string {
  return JSON.stringify(rawPayload(view, rawStage), null, 2);
}

export function rawOptionsFor(stageList: readonly StageName[], t: Translate): RawOption[] {
  return [
    { value: "full", label: t("evolution.detail.raw.full") },
    { value: "context", label: "context" },
    ...stageList.map((name) => ({ value: name, label: name })),
    { value: "report", label: "report" },
  ];
}

/** 便于测试构造空阶段 payload 的类型约束：仅作为编译期检查。 */
export type StagePayloadByName<N extends StageName> = EvolutionStagePayloads[N];

export function aggregateMemberCount(payload: AggregatePayload): number {
  return (payload.members || []).length;
}

export function evaluationHasDecision(payload: EvaluationPayload): boolean {
  return Boolean(payload.decision);
}
