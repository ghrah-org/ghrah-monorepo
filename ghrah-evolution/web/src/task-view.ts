// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

/**
 * 原始 EvolutionTaskView.vue（任务详情：阶段轨道、七个标签页、存储检查器、
 * 原始 JSON 弹窗、报告复制/导出）的严格 TS 移植。模板逐字来自 original。
 */

import { computed, defineComponent, ref, type PropType } from "vue";

import {
  buildTabs,
  computeTotals,
  metricFor as metricForDetail,
  pickMember,
  rawOptionsFor,
  rawTextFor,
  stageClass as stageClassOf,
  stageProgress,
  stageStatus as stageStatusOf,
  type StageName,
  type TabItem,
  type TabName,
} from "./detail.ts";
import {
  decisionClass,
  evidenceText,
  fmtBytes,
  fmtDuration,
  fmtTime,
  hasEvidence,
  labelBadge,
  reportJson,
  shortHash,
  statusClass,
  taskExportName,
} from "./format.ts";
import { createTranslator, detectEvolutionLocale } from "./messages.ts";
import { DETAIL_TEMPLATE } from "./templates.ts";
import type {
  AbilityInfo,
  AdoptionInfo,
  AggregatePayload,
  AnalysisPayload,
  AnalysisRecord,
  AppliedPatch,
  EvaluationPayload,
  EvolutionTaskView,
  IngestPayload,
  ModelAlignment,
  Participation,
  PoolInfo,
  RejectedPatch,
  SynthesisCluster,
  SynthesisPayload,
  TaskReport,
  VerificationCheck,
} from "./types.ts";

export const TaskView = defineComponent({
  name: "EvolutionTaskView",
  props: {
    view: { type: Object as PropType<EvolutionTaskView>, required: true },
    busy: { type: Boolean, default: false },
    live: { type: Boolean, default: true },
  },
  emits: ["start", "retry", "cancel", "adopt", "rollback", "refresh"],
  template: DETAIL_TEMPLATE,
  setup(props, { emit }) {
    const locale = detectEvolutionLocale();
    const t = createTranslator(locale);

    const tab = ref<TabName>("overview");
    const memberKey = ref<string>("");
    const rawOpen = ref(false);
    const rawStage = ref<string>("full");
    const copied = ref("");

    const task = computed(() => props.view.task);
    const context = computed(() => props.view.context || {});
    const ability = computed<AbilityInfo>(() => context.value.ability || {});
    const pool = computed<PoolInfo>(() => context.value.pool || {});
    const stages = computed(() => props.view.stages || {});
    const ingest = computed<IngestPayload>(() => stages.value.ingest?.payload || {});
    const analysis = computed<AnalysisPayload>(() => stages.value.analysis?.payload || {});
    const synthesis = computed<SynthesisPayload>(() => stages.value.synthesis?.payload || {});
    const aggregate = computed<AggregatePayload>(() => stages.value.aggregate?.payload || {});
    const evaluation = computed<EvaluationPayload>(() => stages.value.evaluation?.payload || {});
    const report = computed<TaskReport>(() => props.view.report || {});

    const stageList = computed(() => props.view.stage_order || []);
    const stageNames: Record<StageName, string> = {
      ingest: t("evolution.detail.stages.ingest"),
      analysis: t("evolution.detail.stages.analysis"),
      synthesis: t("evolution.detail.stages.synthesis"),
      aggregate: t("evolution.detail.stages.aggregate"),
      evaluation: t("evolution.detail.stages.evaluation"),
    };
    const stageNotes: Record<StageName, string> = {
      ingest: t("evolution.detail.stageNotes.ingest"),
      analysis: t("evolution.detail.stageNotes.analysis"),
      synthesis: t("evolution.detail.stageNotes.synthesis"),
      aggregate: t("evolution.detail.stageNotes.aggregate"),
      evaluation: t("evolution.detail.stageNotes.evaluation"),
    };

    const goalReport = computed(() => ingest.value.goal_report || {});
    const goalRecords = computed(() => goalReport.value.records || []);
    const participation = computed<Participation>(() => ingest.value.participation || {});
    const participationMembers = computed(() => participation.value.members || []);
    const analysisMembers = computed(() => analysis.value.members || []);
    const synthesisMembers = computed(() => synthesis.value.members || []);
    const evaluationSummary = computed(() => evaluation.value.summary || {});
    const evalSet = computed(() => evaluation.value.eval_set || {});
    const verification = computed(() => evaluation.value.verification || {});
    const alignment = computed<ModelAlignment>(() => evaluation.value.model_alignment || {});
    const adoption = computed<AdoptionInfo | null>(() => evaluation.value.adoption || null);
    const decision = computed<string | null>(() => evaluation.value.decision || null);

    const activeMember = computed(() => pickMember(analysisMembers.value, memberKey.value));
    const activeSynthesis = computed(() => pickMember(synthesisMembers.value, memberKey.value));
    const memberRecords = computed<AnalysisRecord[]>(() => activeMember.value?.records || []);
    const memberClusters = computed<SynthesisCluster[]>(() => activeSynthesis.value?.clusters || []);
    const memberApplied = computed<AppliedPatch[]>(() => activeSynthesis.value?.applied || []);
    const memberRejected = computed<RejectedPatch[]>(() => activeSynthesis.value?.rejected || []);
    const changedFiles = computed(() => Object.keys(activeSynthesis.value?.changed_files || {}));
    const removedFiles = computed(() => activeSynthesis.value?.removed_files || []);

    const totals = computed(() =>
      computeTotals(ingest.value, goalReport.value, pool.value, analysis.value, synthesis.value),
    );

    const tabs = computed<TabItem[]>(() =>
      buildTabs(goalRecords.value.length, totals.value, aggregate.value.members || [], decision.value, t),
    );

    const verificationChecks = computed<VerificationCheck[]>(() => verification.value.checks || []);
    const evaluationCases = computed(() => evaluation.value.cases || []);
    const aggregateMembers = computed(() => aggregate.value.members || []);
    const warnings = computed(() => aggregate.value.warnings || []);

    const newVersion = computed(() => aggregate.value.ability?.new_version || "");
    const baseVersion = computed(
      () => aggregate.value.ability?.base_version || ability.value.version || "",
    );
    const packageDigest = computed(() => aggregate.value.ability?.package_digest || "");
    const candidateVersion = computed(() => newVersion.value || evaluation.value.candidate || "");

    const stageProgressState = computed(() => stageProgress(stageList.value, stages.value));
    const stageDone = computed(() => stageProgressState.value.done);
    const progress = computed(() => stageProgressState.value.percent);

    function metricFor(name: StageName): string {
      return metricForDetail(name, totals.value, baseVersion.value, newVersion.value, decision.value, t);
    }

    function stageStatus(name: StageName): string {
      return stageStatusOf(stages.value, name);
    }

    function stageClass(name: StageName): string {
      return stageClassOf(stages.value, name);
    }

    function setMember(key: string): void {
      memberKey.value = key;
    }

    function openRaw(stage: string): void {
      rawStage.value = stage;
      rawOpen.value = true;
    }

    const rawText = computed(() => rawTextFor(props.view, rawStage.value));
    const rawOptions = computed(() => rawOptionsFor(stageList.value, t));

    async function copyText(value: string, key: string): Promise<void> {
      try {
        await navigator.clipboard.writeText(value);
        copied.value = key;
        window.setTimeout(() => {
          copied.value = "";
        }, 1500);
      } catch {
        copied.value = "";
      }
    }

    function exportReport(): void {
      const blob = new Blob([reportJson(props.view.report)], { type: "application/json" });
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = taskExportName(props.view.task.task_id);
      anchor.click();
      URL.revokeObjectURL(url);
    }

    // 模板里保留原页全部调用名，便于逐字对照 original/EvolutionTaskView.vue。
    return {
      emit,
      t,
      locale,
      tab,
      memberKey,
      rawOpen,
      rawStage,
      copied,
      task,
      context,
      ability,
      pool,
      stages,
      ingest,
      analysis,
      synthesis,
      aggregate,
      evaluation,
      report,
      stageList,
      stageNames,
      stageNotes,
      goalReport,
      goalRecords,
      participation,
      participationMembers,
      analysisMembers,
      synthesisMembers,
      evaluationSummary,
      evalSet,
      verification,
      alignment,
      adoption,
      decision,
      activeMember,
      activeSynthesis,
      memberRecords,
      memberClusters,
      memberApplied,
      memberRejected,
      changedFiles,
      removedFiles,
      totals,
      tabs,
      verificationChecks,
      evaluationCases,
      aggregateMembers,
      warnings,
      newVersion,
      baseVersion,
      packageDigest,
      candidateVersion,
      stageDone,
      progress,
      metricFor,
      stageStatus,
      stageClass,
      statusClass,
      decisionClass,
      fmtDuration,
      fmtBytes,
      fmtTime,
      shortHash,
      labelBadge,
      evidenceText,
      hasEvidence,
      setMember,
      openRaw,
      rawText,
      rawOptions,
      copyText,
      exportReport,
    };
  },
});
