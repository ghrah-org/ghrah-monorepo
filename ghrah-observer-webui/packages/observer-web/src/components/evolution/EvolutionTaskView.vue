<!--
SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>

SPDX-License-Identifier: Apache-2.0
-->

<script setup lang="ts">
import { computed, ref } from "vue";
import { useI18n } from "vue-i18n";

import type { EvolutionStageName, EvolutionTaskView } from "./types.ts";

type StageName = EvolutionStageName;
type TabName = "overview" | StageName | "report";

const props = withDefaults(
  defineProps<{ view: EvolutionTaskView; busy?: boolean; live?: boolean }>(),
  { busy: false, live: true },
);
const emit = defineEmits<{
  start: [];
  retry: [];
  cancel: [];
  adopt: [];
  rollback: [];
  refresh: [];
}>();

const { t } = useI18n();

const tab = ref<TabName>("overview");
const memberKey = ref<string>("");
const rawOpen = ref(false);
const rawStage = ref<string>("full");
const copied = ref("");

const task = computed(() => props.view.task);
const context = computed(() => props.view.context || {});
const ability = computed(() => context.value.ability || {});
const pool = computed(() => context.value.pool || {});
const stages = computed(() => props.view.stages || {});
const ingest = computed(() => stages.value.ingest?.payload || {});
const analysis = computed(() => stages.value.analysis?.payload || {});
const synthesis = computed(() => stages.value.synthesis?.payload || {});
const aggregate = computed(() => stages.value.aggregate?.payload || {});
const evaluation = computed(() => stages.value.evaluation?.payload || {});
const report = computed(() => props.view.report || {});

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
const participation = computed(() => ingest.value.participation || {});
const participationMembers = computed(() => participation.value.members || []);
const analysisMembers = computed(() => analysis.value.members || []);
const synthesisMembers = computed(() => synthesis.value.members || []);
const evaluationSummary = computed(() => evaluation.value.summary || {});
const evalSet = computed(() => evaluation.value.eval_set || {});
const verification = computed(() => evaluation.value.verification || {});
const alignment = computed(() => evaluation.value.model_alignment || {});
const adoption = computed(() => evaluation.value.adoption || null);
const decision = computed(() => evaluation.value.decision || null);

const activeMember = computed(() => {
  const members = analysisMembers.value;
  if (!members.length) return null;
  return members.find((item: any) => item.member_key === memberKey.value) || members[0];
});
const activeSynthesis = computed(() => {
  const members = synthesisMembers.value;
  if (!members.length) return null;
  return members.find((item: any) => item.member_key === memberKey.value) || members[0];
});
const memberRecords = computed(() => activeMember.value?.records || []);
const memberClusters = computed(() => activeSynthesis.value?.clusters || []);
const memberApplied = computed(() => activeSynthesis.value?.applied || []);
const memberRejected = computed(() => activeSynthesis.value?.rejected || []);
const changedFiles = computed(() => Object.keys(activeSynthesis.value?.changed_files || {}));
const removedFiles = computed(() => activeSynthesis.value?.removed_files || []);

const totals = computed(() => {
  const labels = ingest.value.labels || {};
  const values = Object.values(labels) as any[];
  return {
    trajectories: Number(goalReport.value.total || pool.value.count || 0),
    included: Number(goalReport.value.included_count || goalReport.value.included || 0),
    evolvable: Number(participation.value.summary?.evolvable || 0),
    records: Number(analysis.value.summary?.records || 0),
    rejected: Number(analysis.value.summary?.rejected || 0),
    clusters: Number(
      synthesis.value.summary?.clusters ||
        synthesisMembers.value.reduce(
          (sum: number, member: any) => sum + (member.clusters || []).length,
          0,
        ),
    ),
    patches: Number(
      synthesis.value.summary?.patches ||
        synthesisMembers.value.reduce(
          (sum: number, member: any) => sum + (member.applied || []).length,
          0,
        ),
    ),
    pass: values.filter((item) => item?.status === "pass").length,
    fail: values.filter((item) => item?.status === "fail").length,
    unknown: values.filter((item) => item?.status === "unknown").length,
  };
});

const tabs = computed(() => [
  { id: "overview" as const, label: t("evolution.detail.tabs.overview"), count: null },
  {
    id: "ingest" as const,
    label: t("evolution.detail.tabs.ingest"),
    count: goalRecords.value.length,
  },
  {
    id: "analysis" as const,
    label: t("evolution.detail.tabs.analysis"),
    count: totals.value.records,
  },
  {
    id: "synthesis" as const,
    label: t("evolution.detail.tabs.synthesis"),
    count: totals.value.patches,
  },
  {
    id: "aggregate" as const,
    label: t("evolution.detail.tabs.aggregate"),
    count: (aggregate.value.members || []).length,
  },
  {
    id: "evaluation" as const,
    label: t("evolution.detail.tabs.evaluation"),
    count: evaluation.value.decision ? 1 : null,
  },
  { id: "report" as const, label: t("evolution.detail.tabs.report"), count: null },
]);

const verificationChecks = computed(() => verification.value.checks || []);
const evaluationCases = computed(() => evaluation.value.cases || []);
const aggregateMembers = computed(() => aggregate.value.members || []);
const warnings = computed(() => aggregate.value.warnings || []);

const newVersion = computed(() => aggregate.value.ability?.new_version || "");
const baseVersion = computed(
  () => aggregate.value.ability?.base_version || ability.value.version || "",
);
const packageDigest = computed(() => aggregate.value.ability?.package_digest || "");
const candidateVersion = computed(() => newVersion.value || evaluation.value.candidate || "");

const stageDone = computed(() => stageList.value.filter((name) => stages.value[name]).length);
const progress = computed(() =>
  stageList.value.length ? Math.round((stageDone.value / stageList.value.length) * 100) : 0,
);

function metricFor(name: StageName): string {
  if (name === "ingest") return `${totals.value.trajectories} ${t("evolution.detail.units.traj")}`;
  if (name === "analysis") return `${totals.value.records} ${t("evolution.detail.units.records")}`;
  if (name === "synthesis") return `${totals.value.patches} ${t("evolution.detail.units.patches")}`;
  if (name === "aggregate") return `${baseVersion.value || "—"} → ${newVersion.value || "—"}`;
  return t(`evolution.detail.decisions.${decision.value || "pending"}`);
}

function stageStatus(name: StageName): string {
  return stages.value[name]?.status || "pending";
}

function stageClass(name: StageName): string {
  const status = stageStatus(name);
  if (status === "failed") return "danger";
  if (status === "running") return "active";
  if (stages.value[name]) return "done";
  return "";
}

function statusClass(status: string): string {
  if (status === "failed" || status === "rejected") return "danger";
  if (["queued", "ingesting", "analyzing", "running", "aggregating", "evaluating"].includes(status))
    return "active";
  if (status === "done") return "done";
  return "";
}

function decisionClass(value: string | null): string {
  if (value === "adopt") return "done";
  if (value === "reject") return "danger";
  return "warn";
}

function fmtDuration(ms: number | null | undefined): string {
  if (ms === null || ms === undefined) return "—";
  const total = Math.max(0, Math.round(ms));
  if (total < 1000) return `${total}ms`;
  const seconds = Math.floor(total / 1000);
  if (seconds < 60) return `${seconds}s`;
  const minutes = Math.floor(seconds / 60);
  return `${minutes}m ${seconds % 60}s`;
}

function fmtBytes(bytes: number | null | undefined): string {
  if (bytes === null || bytes === undefined) return "—";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(2)} MB`;
}

function fmtTime(iso?: string | null): string {
  if (!iso) return "—";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  return new Intl.DateTimeFormat(undefined, {
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).format(date);
}

function shortHash(value?: string | null): string {
  if (!value) return "—";
  return value.length > 18 ? `${value.slice(0, 18)}…` : value;
}

function labelBadge(status?: string): string {
  if (status === "pass") return "done";
  if (status === "fail") return "danger";
  return "warn";
}

function evidenceText(value: unknown): string {
  if (value === null || value === undefined) return "—";
  if (typeof value === "string") return value.trim() || "—";
  if (Array.isArray(value)) {
    const parts = value.map((item) => {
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

function hasEvidence(value: unknown): boolean {
  return evidenceText(value) !== "—";
}

function setMember(key: string): void {
  memberKey.value = key;
}

function openRaw(stage: string): void {
  rawStage.value = stage;
  rawOpen.value = true;
}

const rawText = computed(() => {
  const source =
    rawStage.value === "full"
      ? props.view
      : rawStage.value === "context"
        ? { context: props.view.context, context_meta: props.view.context_meta }
        : rawStage.value === "report"
          ? props.view.report
          : stages.value[rawStage.value as StageName]?.payload;
  return JSON.stringify(source, null, 2);
});

const rawOptions = computed(() => [
  { value: "full", label: t("evolution.detail.raw.full") },
  { value: "context", label: "context" },
  ...stageList.value.map((name) => ({ value: name, label: name })),
  { value: "report", label: "report" },
]);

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
  const blob = new Blob([JSON.stringify(props.view.report || {}, null, 2)], {
    type: "application/json",
  });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = `${props.view.task.task_id}-report.json`;
  anchor.click();
  URL.revokeObjectURL(url);
}
</script>

<template>
  <section class="evo-detail">
    <header class="evo-hero">
      <div class="evo-eyebrow">{{ t("evolution.detail.eyebrow") }}</div>
      <div class="evo-hero-row">
        <div class="evo-title-wrap">
          <h2 class="evo-title">{{ task.task_id }}</h2>
          <span class="evo-chip" :class="statusClass(task.status)">
            <span class="evo-dot"></span>{{ t(`evolution.status.${task.status}`) }}
          </span>
          <span v-if="decision" class="evo-chip" :class="decisionClass(decision)">
            {{ t(`evolution.detail.decisions.${decision}`) }}
          </span>
          <span v-if="task.error_code" class="evo-chip mono">{{ task.error_code }}</span>
        </div>
        <div class="evo-hero-actions">
          <button class="evo-btn" type="button" @click="openRaw('full')">
            {{ t("evolution.detail.actions.raw") }}
          </button>
          <button class="evo-btn primary" type="button" @click="exportReport">
            {{ t("evolution.detail.actions.export") }}
          </button>
          <button
            class="evo-btn"
            type="button"
            :disabled="!view.capabilities.refresh || busy"
            @click="emit('refresh')"
          >
            {{ t("evolution.detail.actions.refresh") }}
          </button>
        </div>
      </div>
      <div class="evo-meta">
        <span class="mono">{{ ability.full_name || "—" }}</span>
        <span class="evo-sep">·</span>
        <span>{{ t("evolution.detail.meta.pool") }} {{ pool.count ?? totals.trajectories }}</span>
        <span class="evo-sep">·</span>
        <span>{{ fmtTime(task.created_at) }}</span>
        <span class="evo-sep">·</span>
        <span>{{ t("evolution.detail.meta.duration") }} {{ fmtDuration(task.duration_ms) }}</span>
        <span class="evo-sep">·</span>
        <span
          >{{ t("evolution.detail.meta.payload") }}
          {{ fmtBytes(view.storage.bytes.context_plus_stages) }}</span
        >
        <span v-if="evalSet.set_id" class="evo-sep">·</span>
        <span v-if="evalSet.set_id" class="mono">{{ evalSet.set_id }}</span>
      </div>
    </header>

    <nav class="evo-rail" :aria-label="t('evolution.detail.stages.label')">
      <div class="evo-rail-line">
        <i :style="{ width: `${progress}%` }"></i>
      </div>
      <button
        v-for="(name, index) in stageList"
        :key="name"
        class="evo-stage"
        :class="stageClass(name)"
        type="button"
        @click="tab = name"
      >
        <span class="evo-stage-num">{{ stageStatus(name) === "done" ? "✓" : index + 1 }}</span>
        <span class="evo-stage-name">{{ stageNames[name] }}</span>
        <span class="evo-stage-metric">{{ metricFor(name) }}</span>
      </button>
    </nav>

    <nav class="evo-tabs">
      <button
        v-for="item in tabs"
        :key="item.id"
        class="evo-tab"
        :class="{ active: tab === item.id }"
        type="button"
        @click="tab = item.id"
      >
        {{ item.label }}
        <span v-if="item.count !== null" class="evo-tab-count">{{ item.count }}</span>
      </button>
    </nav>

    <div class="evo-grid">
      <main class="evo-main">
        <template v-if="tab === 'overview'">
          <div class="evo-kpis">
            <div class="evo-kpi">
              <div class="evo-kpi-value">{{ totals.trajectories }}</div>
              <div class="evo-kpi-label">{{ t("evolution.detail.overview.trajectories") }}</div>
              <div class="evo-kpi-hint">
                {{ t("evolution.detail.overview.included") }} {{ totals.included }}
              </div>
            </div>
            <div class="evo-kpi">
              <div class="evo-kpi-value">{{ totals.records }}</div>
              <div class="evo-kpi-label">{{ t("evolution.detail.overview.records") }}</div>
              <div class="evo-kpi-hint">
                {{ totals.rejected }} {{ t("evolution.detail.overview.rejected") }}
              </div>
            </div>
            <div class="evo-kpi">
              <div class="evo-kpi-value">{{ totals.patches }}</div>
              <div class="evo-kpi-label">{{ t("evolution.detail.overview.patches") }}</div>
              <div class="evo-kpi-hint">
                {{ totals.clusters }} {{ t("evolution.detail.overview.clusters") }}
              </div>
            </div>
            <div class="evo-kpi" :class="{ good: newVersion }">
              <div class="evo-kpi-value">{{ newVersion || "—" }}</div>
              <div class="evo-kpi-label">{{ t("evolution.detail.overview.version") }}</div>
              <div class="evo-kpi-hint">
                {{ baseVersion || t("evolution.detail.overview.noVersion") }}
              </div>
            </div>
          </div>

          <div class="evo-two-col">
            <div class="evo-card">
              <div class="evo-card-head">
                <div>
                  <div class="evo-card-title">{{ t("evolution.detail.overview.flow") }}</div>
                  <div class="evo-card-sub">{{ t("evolution.detail.overview.flowSub") }}</div>
                </div>
                <span class="evo-chip" :class="statusClass(task.status)">
                  {{
                    t("evolution.detail.overview.stageCount", {
                      done: stageDone,
                      total: stageList.length,
                    })
                  }}
                </span>
              </div>
              <div class="evo-card-body">
                <button
                  v-for="name in stageList"
                  :key="name"
                  class="evo-stage-row"
                  type="button"
                  @click="tab = name"
                >
                  <span class="evo-stage-row-name">{{ stageNames[name] }}</span>
                  <span class="evo-stage-row-note">{{ stageNotes[name] }}</span>
                  <span class="evo-chip" :class="stageClass(name)">
                    {{ stageStatus(name) }}
                  </span>
                  <span class="mono evo-stage-row-size">{{
                    fmtBytes(stages[name]?.payload_bytes)
                  }}</span>
                </button>
              </div>
            </div>

            <div class="evo-card">
              <div class="evo-card-head">
                <div>
                  <div class="evo-card-title">{{ t("evolution.detail.overview.report") }}</div>
                  <div class="evo-card-sub">{{ t("evolution.detail.overview.reportSub") }}</div>
                </div>
                <button class="evo-link" type="button" @click="tab = 'report'">
                  {{ t("evolution.detail.actions.open") }}
                </button>
              </div>
              <div class="evo-card-body">
                <div class="evo-kv">
                  <span>{{ t("evolution.detail.report.problems") }}</span>
                  <b>{{ (report.problems || []).length }}</b>
                </div>
                <div class="evo-kv">
                  <span>{{ t("evolution.detail.report.changes") }}</span>
                  <b>{{ (report.changes || []).length }}</b>
                </div>
                <div class="evo-kv">
                  <span>{{ t("evolution.detail.report.verification") }}</span>
                  <b>{{ report.verification?.ok ? "ok" : "—" }}</b>
                </div>
                <div class="evo-kv">
                  <span>{{ t("evolution.detail.report.version") }}</span>
                  <b>{{ report.version?.candidate_version || newVersion || "—" }}</b>
                </div>
                <div class="evo-kv">
                  <span>{{ t("evolution.detail.overview.decision") }}</span>
                  <b>{{ decision || "—" }}</b>
                </div>
              </div>
            </div>
          </div>

          <div class="evo-card">
            <div class="evo-card-head">
              <div>
                <div class="evo-card-title">{{ t("evolution.detail.overview.meta") }}</div>
                <div class="evo-card-sub">{{ t("evolution.detail.overview.metaSub") }}</div>
              </div>
            </div>
            <div class="evo-card-body evo-meta-grid">
              <div class="evo-kv">
                <span>{{ t("evolution.detail.overview.ability") }}</span>
                <b class="mono">{{ ability.full_name || "—" }}</b>
              </div>
              <div class="evo-kv">
                <span>{{ t("evolution.detail.overview.baseVersion") }}</span>
                <b>{{ baseVersion || "—" }}</b>
              </div>
              <div class="evo-kv">
                <span>{{ t("evolution.detail.overview.digest") }}</span>
                <b class="mono" :title="packageDigest">{{ shortHash(packageDigest) }}</b>
              </div>
              <div class="evo-kv">
                <span>{{ t("evolution.detail.overview.poolHash") }}</span>
                <b class="mono" :title="pool.sha256">{{ shortHash(pool.sha256) }}</b>
              </div>
              <div class="evo-kv">
                <span>{{ t("evolution.detail.overview.finished") }}</span>
                <b>{{ fmtTime(task.finished_at) }}</b>
              </div>
              <div class="evo-kv">
                <span>{{ t("evolution.detail.overview.stages") }}</span>
                <b>{{ stageDone }}/{{ stageList.length }}</b>
              </div>
            </div>
          </div>
        </template>

        <template v-else-if="tab === 'ingest'">
          <div class="evo-kpis">
            <div class="evo-kpi">
              <div class="evo-kpi-value">{{ totals.trajectories }}</div>
              <div class="evo-kpi-label">{{ t("evolution.detail.ingest.total") }}</div>
            </div>
            <div class="evo-kpi good">
              <div class="evo-kpi-value">{{ totals.included }}</div>
              <div class="evo-kpi-label">{{ t("evolution.detail.ingest.included") }}</div>
            </div>
            <div class="evo-kpi">
              <div class="evo-kpi-value">{{ totals.pass }}/{{ totals.fail }}</div>
              <div class="evo-kpi-label">{{ t("evolution.detail.ingest.labels") }}</div>
              <div class="evo-kpi-hint">{{ totals.unknown }} unknown</div>
            </div>
            <div class="evo-kpi">
              <div class="evo-kpi-value">{{ totals.evolvable }}</div>
              <div class="evo-kpi-label">{{ t("evolution.detail.ingest.evolvable") }}</div>
              <div class="evo-kpi-hint">{{ participationMembers.length }} members</div>
            </div>
          </div>

          <div class="evo-card">
            <div class="evo-card-head">
              <div>
                <div class="evo-card-title">{{ t("evolution.detail.ingest.goalTitle") }}</div>
                <div class="evo-card-sub">{{ t("evolution.detail.ingest.goalSub") }}</div>
              </div>
              <span class="evo-chip mono">{{ evalSet.set_id || "—" }}</span>
            </div>
            <div class="evo-card-body evo-table-wrap">
              <table class="evo-table">
                <thead>
                  <tr>
                    <th>{{ t("evolution.detail.ingest.trajectory") }}</th>
                    <th>{{ t("evolution.detail.ingest.result") }}</th>
                    <th>{{ t("evolution.detail.ingest.taskType") }}</th>
                    <th>{{ t("evolution.detail.ingest.mainGoal") }}</th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-for="row in goalRecords.slice(0, 40)" :key="row.traj_id">
                    <td class="mono">{{ row.traj_id }}</td>
                    <td>
                      <span class="evo-chip" :class="labelBadge(row.filter_status)">
                        {{ row.filter_status || "—" }}
                      </span>
                    </td>
                    <td>{{ row.decision?.task_type || "—" }}</td>
                    <td class="evo-clamp">{{ row.decision?.main_goal || "—" }}</td>
                  </tr>
                  <tr v-if="!goalRecords.length">
                    <td colspan="4" class="evo-empty">{{ t("evolution.detail.empty") }}</td>
                  </tr>
                </tbody>
              </table>
            </div>
          </div>

          <div class="evo-card">
            <div class="evo-card-head">
              <div>
                <div class="evo-card-title">{{ t("evolution.detail.ingest.participation") }}</div>
                <div class="evo-card-sub">{{ t("evolution.detail.ingest.participationSub") }}</div>
              </div>
            </div>
            <div class="evo-card-body evo-table-wrap">
              <table class="evo-table">
                <thead>
                  <tr>
                    <th>{{ t("evolution.detail.ingest.member") }}</th>
                    <th>{{ t("evolution.detail.ingest.type") }}</th>
                    <th>{{ t("evolution.detail.ingest.evidence") }}</th>
                    <th>{{ t("evolution.detail.ingest.confidence") }}</th>
                    <th>{{ t("evolution.detail.ingest.status") }}</th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-for="member in participationMembers" :key="member.key">
                    <td class="mono">{{ member.key }}</td>
                    <td>
                      <span class="evo-chip" :class="member.type === 'skill' ? 'accent' : ''">
                        {{ member.type || "—" }}
                      </span>
                    </td>
                    <td class="mono">
                      {{
                        t("evolution.detail.ingest.calledLoaded", {
                          called: member.evidence?.called ?? 0,
                          loaded: member.evidence?.loaded ?? 0,
                        })
                      }}
                    </td>
                    <td>{{ member.confidence || "—" }}</td>
                    <td>
                      <span class="evo-chip" :class="member.evolvable ? 'done' : ''">
                        {{ member.status || "—" }}
                      </span>
                    </td>
                  </tr>
                  <tr v-if="!participationMembers.length">
                    <td colspan="5" class="evo-empty">{{ t("evolution.detail.empty") }}</td>
                  </tr>
                </tbody>
              </table>
            </div>
          </div>
        </template>

        <template v-else-if="tab === 'analysis'">
          <div class="evo-kpis">
            <div class="evo-kpi">
              <div class="evo-kpi-value">{{ totals.records }}</div>
              <div class="evo-kpi-label">{{ t("evolution.detail.analysis.records") }}</div>
            </div>
            <div class="evo-kpi">
              <div class="evo-kpi-value">{{ totals.rejected }}</div>
              <div class="evo-kpi-label">{{ t("evolution.detail.analysis.rejected") }}</div>
            </div>
            <div class="evo-kpi">
              <div class="evo-kpi-value">{{ analysisMembers.length }}</div>
              <div class="evo-kpi-label">{{ t("evolution.detail.analysis.members") }}</div>
            </div>
          </div>

          <div class="evo-toolbar">
            <span class="evo-toolbar-label">{{ t("evolution.detail.analysis.member") }}</span>
            <button
              v-for="member in analysisMembers"
              :key="member.member_key"
              class="evo-pill"
              :class="{ active: activeMember?.member_key === member.member_key }"
              type="button"
              @click="setMember(member.member_key)"
            >
              {{ member.member_key }}
              <span>{{ (member.records || []).length }}</span>
            </button>
          </div>

          <div v-if="activeMember" class="evo-card">
            <div class="evo-card-head">
              <div>
                <div class="evo-card-title">{{ activeMember.member_key }}</div>
                <div class="evo-card-sub">
                  {{ memberRecords.length }} {{ t("evolution.detail.analysis.records") }} ·
                  {{ activeMember.rejected || 0 }} {{ t("evolution.detail.analysis.rejected") }}
                </div>
              </div>
              <span class="evo-chip" :class="activeMember.status === 'succeeded' ? 'done' : ''">
                {{ activeMember.status || "—" }}
              </span>
            </div>
            <div class="evo-card-body">
              <div v-for="record in memberRecords" :key="record.record_id" class="evo-record">
                <div class="evo-record-head">
                  <span class="mono">{{ record.record_id }}</span>
                  <span class="evo-chip" :class="labelBadge(record.label?.status)">
                    {{ record.label?.status || "unknown" }}
                  </span>
                  <span class="evo-faint">{{ record.role || "—" }}</span>
                </div>
                <div class="evo-record-grid">
                  <div>
                    <span class="evo-faint">{{ t("evolution.detail.analysis.failure") }}</span>
                    <p>
                      {{
                        evidenceText(
                          record.failure_causes?.length
                            ? record.failure_causes
                            : record.failure_memory,
                        )
                      }}
                    </p>
                  </div>
                  <div>
                    <span class="evo-faint">{{ t("evolution.detail.analysis.success") }}</span>
                    <p>
                      {{
                        evidenceText(
                          record.success_memory?.length ? record.success_memory : record.lean_path,
                        )
                      }}
                    </p>
                  </div>
                </div>
                <div v-if="hasEvidence(record.novel_knowledge)" class="evo-record-note">
                  {{ evidenceText(record.novel_knowledge) }}
                </div>
              </div>
              <div v-if="!memberRecords.length" class="evo-empty">
                {{ t("evolution.detail.empty") }}
              </div>
            </div>
          </div>
          <div v-else class="evo-empty">{{ t("evolution.detail.empty") }}</div>
        </template>

        <template v-else-if="tab === 'synthesis'">
          <div class="evo-kpis">
            <div class="evo-kpi">
              <div class="evo-kpi-value">{{ totals.clusters }}</div>
              <div class="evo-kpi-label">{{ t("evolution.detail.synthesis.clusters") }}</div>
            </div>
            <div class="evo-kpi">
              <div class="evo-kpi-value">{{ totals.patches }}</div>
              <div class="evo-kpi-label">{{ t("evolution.detail.synthesis.patches") }}</div>
            </div>
            <div class="evo-kpi">
              <div class="evo-kpi-value">{{ synthesisMembers.length }}</div>
              <div class="evo-kpi-label">{{ t("evolution.detail.synthesis.members") }}</div>
            </div>
          </div>

          <div class="evo-toolbar">
            <span class="evo-toolbar-label">{{ t("evolution.detail.synthesis.member") }}</span>
            <button
              v-for="member in synthesisMembers"
              :key="member.member_key"
              class="evo-pill"
              :class="{ active: activeSynthesis?.member_key === member.member_key }"
              type="button"
              @click="setMember(member.member_key)"
            >
              {{ member.member_key }}
              <span>{{ (member.clusters || []).length }}</span>
            </button>
          </div>

          <div v-if="activeSynthesis" class="evo-two-col">
            <div class="evo-card">
              <div class="evo-card-head">
                <div>
                  <div class="evo-card-title">
                    {{ t("evolution.detail.synthesis.clusterTitle") }}
                  </div>
                  <div class="evo-card-sub">
                    {{ activeSynthesis.member_key }} ·
                    {{ activeSynthesis.patch_changes || 0 }} patch changes
                  </div>
                </div>
              </div>
              <div class="evo-card-body">
                <div
                  v-for="cluster in memberClusters"
                  :key="cluster.cluster_id"
                  class="evo-cluster"
                >
                  <div class="evo-cluster-head">
                    <b>{{ cluster.title || cluster.cluster_id }}</b>
                    <span class="evo-chip">{{ cluster.count || 0 }}</span>
                  </div>
                  <p>{{ cluster.mechanism || "—" }}</p>
                  <div class="evo-faint mono">
                    {{ (cluster.record_ids || []).length }} records · basis
                    {{ cluster.basis || "—" }}
                  </div>
                </div>
                <div v-if="!memberClusters.length" class="evo-empty">
                  {{ t("evolution.detail.empty") }}
                </div>
              </div>
            </div>

            <div class="evo-card">
              <div class="evo-card-head">
                <div>
                  <div class="evo-card-title">
                    {{ t("evolution.detail.synthesis.patchesTitle") }}
                  </div>
                  <div class="evo-card-sub">
                    {{ memberApplied.length }} applied · {{ memberRejected.length }} rejected
                  </div>
                </div>
              </div>
              <div class="evo-card-body">
                <div
                  v-for="patch in memberApplied"
                  :key="`${patch.file}-${patch.op}`"
                  class="evo-patch"
                >
                  <span class="evo-chip accent">{{ patch.op }}</span>
                  <span class="mono evo-patch-file">{{ patch.file }}</span>
                  <span class="evo-faint">{{ patch.rationale || "—" }}</span>
                </div>
                <div
                  v-for="item in memberRejected"
                  :key="item.patch?.file"
                  class="evo-patch rejected"
                >
                  <span class="evo-chip danger">{{ item.patch?.op || "reject" }}</span>
                  <span class="mono evo-patch-file">{{ item.patch?.file }}</span>
                  <span class="evo-faint">{{ item.reason || "—" }}</span>
                </div>
                <div v-if="!memberApplied.length && !memberRejected.length" class="evo-empty">
                  {{ t("evolution.detail.empty") }}
                </div>
                <div v-if="changedFiles.length" class="evo-files">
                  <span class="evo-faint">{{ t("evolution.detail.synthesis.changedFiles") }}</span>
                  <span v-for="file in changedFiles" :key="file" class="evo-file mono">{{
                    file
                  }}</span>
                </div>
                <div v-if="removedFiles.length" class="evo-files">
                  <span class="evo-faint">{{ t("evolution.detail.synthesis.removedFiles") }}</span>
                  <span v-for="file in removedFiles" :key="file" class="evo-file mono">{{
                    file
                  }}</span>
                </div>
              </div>
            </div>
          </div>
        </template>

        <template v-else-if="tab === 'aggregate'">
          <div class="evo-kpis">
            <div class="evo-kpi good">
              <div class="evo-kpi-value">{{ newVersion || "—" }}</div>
              <div class="evo-kpi-label">{{ t("evolution.detail.aggregate.candidate") }}</div>
            </div>
            <div class="evo-kpi">
              <div class="evo-kpi-value">{{ baseVersion || "—" }}</div>
              <div class="evo-kpi-label">{{ t("evolution.detail.aggregate.base") }}</div>
            </div>
            <div class="evo-kpi">
              <div class="evo-kpi-value">{{ aggregateMembers.length }}</div>
              <div class="evo-kpi-label">{{ t("evolution.detail.aggregate.members") }}</div>
            </div>
            <div class="evo-kpi">
              <div class="evo-kpi-value">{{ warnings.length }}</div>
              <div class="evo-kpi-label">{{ t("evolution.detail.aggregate.warnings") }}</div>
            </div>
          </div>

          <div class="evo-card">
            <div class="evo-card-head">
              <div>
                <div class="evo-card-title">{{ t("evolution.detail.aggregate.abilityTitle") }}</div>
                <div class="evo-card-sub">
                  {{ t("evolution.detail.aggregate.abilitySub") }}
                </div>
              </div>
              <span class="evo-chip" :class="aggregate.status === 'ready' ? 'done' : 'warn'">
                {{ aggregate.status || "—" }}
              </span>
            </div>
            <div class="evo-card-body">
              <div class="evo-kv">
                <span>{{ t("evolution.detail.aggregate.ability") }}</span>
                <b class="mono">{{ aggregate.ability?.full_name || ability.full_name || "—" }}</b>
              </div>
              <div class="evo-kv">
                <span>{{ t("evolution.detail.aggregate.version") }}</span>
                <b>{{ baseVersion || "—" }} → {{ newVersion || "—" }}</b>
              </div>
              <div class="evo-kv">
                <span>{{ t("evolution.detail.aggregate.digest") }}</span>
                <b class="mono evo-wrap" :title="packageDigest">{{ packageDigest || "—" }}</b>
              </div>
            </div>
          </div>

          <div class="evo-card">
            <div class="evo-card-head">
              <div>
                <div class="evo-card-title">{{ t("evolution.detail.aggregate.memberTitle") }}</div>
                <div class="evo-card-sub">{{ t("evolution.detail.aggregate.memberSub") }}</div>
              </div>
            </div>
            <div class="evo-card-body evo-table-wrap">
              <table class="evo-table">
                <thead>
                  <tr>
                    <th>{{ t("evolution.detail.aggregate.member") }}</th>
                    <th>{{ t("evolution.detail.aggregate.added") }}</th>
                    <th>{{ t("evolution.detail.aggregate.changed") }}</th>
                    <th>{{ t("evolution.detail.aggregate.removed") }}</th>
                    <th>{{ t("evolution.detail.aggregate.patchChanges") }}</th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-for="member in aggregateMembers" :key="member.member_key">
                    <td class="mono">{{ member.member_key }}</td>
                    <td>{{ (member.files_added || []).length }}</td>
                    <td>{{ (member.files_changed || []).length }}</td>
                    <td>{{ (member.files_removed || []).length }}</td>
                    <td>{{ member.patch_changes || 0 }}</td>
                  </tr>
                  <tr v-if="!aggregateMembers.length">
                    <td colspan="5" class="evo-empty">{{ t("evolution.detail.empty") }}</td>
                  </tr>
                </tbody>
              </table>
            </div>
            <div v-if="warnings.length" class="evo-card-body">
              <div v-for="warning in warnings" :key="warning" class="evo-callout warn">
                {{ warning }}
              </div>
            </div>
          </div>
        </template>

        <template v-else-if="tab === 'evaluation'">
          <div class="evo-kpis">
            <div class="evo-kpi" :class="{ good: verification.ok, bad: !verification.ok }">
              <div class="evo-kpi-value">
                {{ verificationChecks.filter((item: any) => item.ok).length }}/{{
                  verificationChecks.length
                }}
              </div>
              <div class="evo-kpi-label">{{ t("evolution.detail.evaluation.verification") }}</div>
              <div class="evo-kpi-hint">{{ verification.ok ? "ok" : "failed" }}</div>
            </div>
            <div class="evo-kpi">
              <div class="evo-kpi-value">{{ evaluationCases.length }}</div>
              <div class="evo-kpi-label">{{ t("evolution.detail.evaluation.cases") }}</div>
              <div class="evo-kpi-hint">
                {{ evalSet.not_replayable ? "not replayable" : "replay" }}
              </div>
            </div>
            <div class="evo-kpi">
              <div class="evo-kpi-value">{{ candidateVersion || "—" }}</div>
              <div class="evo-kpi-label">{{ t("evolution.detail.evaluation.candidate") }}</div>
            </div>
            <div class="evo-kpi">
              <div class="evo-kpi-value">{{ decision || "—" }}</div>
              <div class="evo-kpi-label">{{ t("evolution.detail.evaluation.decision") }}</div>
            </div>
          </div>

          <div v-if="decision === 'manual_review'" class="evo-callout warn">
            <b>{{ t("evolution.detail.evaluation.manualTitle") }}</b>
            <span>{{ t("evolution.detail.evaluation.manualText") }}</span>
          </div>

          <div class="evo-two-col">
            <div class="evo-card">
              <div class="evo-card-head">
                <div>
                  <div class="evo-card-title">{{ t("evolution.detail.evaluation.checks") }}</div>
                  <div class="evo-card-sub">{{ t("evolution.detail.evaluation.checksSub") }}</div>
                </div>
                <span class="evo-chip mono">{{ shortHash(verification.digest) }}</span>
              </div>
              <div class="evo-card-body">
                <div v-for="check in verificationChecks" :key="check.id" class="evo-check">
                  <span class="evo-check-icon" :class="{ bad: !check.ok }">{{
                    check.ok ? "✓" : "✗"
                  }}</span>
                  <span class="mono">{{ check.id }}</span>
                  <span class="evo-faint">{{ check.detail || "—" }}</span>
                </div>
                <div v-if="!verificationChecks.length" class="evo-empty">
                  {{ t("evolution.detail.empty") }}
                </div>
              </div>
            </div>

            <div class="evo-card">
              <div class="evo-card-head">
                <div>
                  <div class="evo-card-title">{{ t("evolution.detail.evaluation.evalSet") }}</div>
                  <div class="evo-card-sub">{{ evalSet.set_id || "—" }}</div>
                </div>
              </div>
              <div class="evo-card-body">
                <div class="evo-kv">
                  <span>{{ t("evolution.detail.evaluation.positives") }}</span>
                  <b>{{ evalSet.positives ?? "—" }}</b>
                </div>
                <div class="evo-kv">
                  <span>{{ t("evolution.detail.evaluation.replayable") }}</span>
                  <b>{{ evalSet.not_replayable ? "no" : "yes" }}</b>
                </div>
                <div class="evo-kv">
                  <span>{{ t("evolution.detail.evaluation.labelDigest") }}</span>
                  <b class="mono">{{ shortHash(evalSet.label_snapshot_sha256) }}</b>
                </div>
                <div class="evo-kv">
                  <span>{{ t("evolution.detail.evaluation.aligned") }}</span>
                  <b>{{ alignment.aligned ? "yes" : "no" }}</b>
                </div>
                <div class="evo-kv">
                  <span>{{ t("evolution.detail.evaluation.model") }}</span>
                  <b>{{ alignment.used_model || "unknown" }}</b>
                </div>
                <div class="evo-kv">
                  <span>{{ t("evolution.detail.evaluation.mismatch") }}</span>
                  <b>{{ (alignment.mismatch_cases || []).length }}</b>
                </div>
                <div class="evo-kv">
                  <span>{{ t("evolution.detail.evaluation.budget") }}</span>
                  <b>{{ evaluationSummary.budget_stopped ? "stopped" : "ok" }}</b>
                </div>
              </div>
            </div>
          </div>

          <div class="evo-card">
            <div class="evo-card-head">
              <div>
                <div class="evo-card-title">{{ t("evolution.detail.evaluation.adoptTitle") }}</div>
                <div class="evo-card-sub">{{ t("evolution.detail.evaluation.adoptSub") }}</div>
              </div>
              <span v-if="adoption" class="evo-chip done">
                {{ t("evolution.detail.evaluation.adopted") }} {{ adoption.version || "" }}
              </span>
            </div>
            <div class="evo-card-body evo-actions-row">
              <button
                class="evo-btn primary"
                type="button"
                :disabled="!view.capabilities.adopt || busy"
                @click="emit('adopt')"
              >
                {{ t("evolution.detail.evaluation.adopt") }}
              </button>
              <button
                class="evo-btn danger"
                type="button"
                :disabled="!view.capabilities.rollback || busy"
                @click="emit('rollback')"
              >
                {{ t("evolution.detail.evaluation.rollback") }}
              </button>
              <span class="evo-faint">
                {{
                  adoption
                    ? adoption.full_name || adoption.version
                    : t("evolution.detail.evaluation.notAdopted")
                }}
              </span>
            </div>
          </div>
        </template>

        <template v-else-if="tab === 'report'">
          <div class="evo-card">
            <div class="evo-card-head">
              <div>
                <div class="evo-card-title">{{ t("evolution.detail.report.title") }}</div>
                <div class="evo-card-sub">{{ t("evolution.detail.report.sub") }}</div>
              </div>
              <div class="evo-hero-actions">
                <button
                  class="evo-btn"
                  type="button"
                  @click="copyText(JSON.stringify(report, null, 2), 'report')"
                >
                  {{
                    copied === "report"
                      ? t("evolution.detail.actions.copied")
                      : t("evolution.detail.actions.copy")
                  }}
                </button>
                <button class="evo-btn" type="button" @click="exportReport">
                  {{ t("evolution.detail.actions.export") }}
                </button>
              </div>
            </div>
            <div class="evo-card-body">
              <div class="evo-kpis compact">
                <div class="evo-kpi">
                  <div class="evo-kpi-value">{{ report.summary?.trajectories ?? "—" }}</div>
                  <div class="evo-kpi-label">{{ t("evolution.detail.report.trajectories") }}</div>
                </div>
                <div class="evo-kpi">
                  <div class="evo-kpi-value">{{ report.summary?.records ?? "—" }}</div>
                  <div class="evo-kpi-label">{{ t("evolution.detail.report.records") }}</div>
                </div>
                <div class="evo-kpi">
                  <div class="evo-kpi-value">{{ report.summary?.changes ?? "—" }}</div>
                  <div class="evo-kpi-label">{{ t("evolution.detail.report.changes") }}</div>
                </div>
                <div class="evo-kpi" :class="{ good: report.verification?.ok }">
                  <div class="evo-kpi-value">{{ report.verification?.ok ? "ok" : "—" }}</div>
                  <div class="evo-kpi-label">{{ t("evolution.detail.report.verification") }}</div>
                </div>
              </div>
              <div v-if="(report.notices || []).length" class="evo-report-outcome">
                <div class="evo-report-outcome-label">
                  {{ t("evolution.detail.report.outcome") }}
                </div>
                <ul class="evo-report-outcome-list">
                  <li v-for="notice in report.notices" :key="notice">{{ notice }}</li>
                </ul>
              </div>
              <div class="evo-report-grid">
                <div>
                  <div class="evo-report-label">{{ t("evolution.detail.report.problems") }}</div>
                  <div
                    v-for="(item, index) in report.problems || []"
                    :key="index"
                    class="evo-report-item"
                  >
                    <b class="mono">{{ item.member_key || "—" }}</b>
                    <span>{{ item.title || "—" }}</span>
                  </div>
                  <div v-if="!(report.problems || []).length" class="evo-empty">
                    {{ t("evolution.detail.report.noProblems") }}
                  </div>
                </div>
                <div>
                  <div class="evo-report-label">{{ t("evolution.detail.report.changes") }}</div>
                  <div
                    v-for="item in report.changes || []"
                    :key="item.member_key"
                    class="evo-report-item"
                  >
                    <b class="mono">{{ item.member_key || "—" }}</b>
                    <span>{{ item.files || 0 }} files · {{ item.applied || 0 }} applied</span>
                  </div>
                  <div v-if="!(report.changes || []).length" class="evo-empty">
                    {{ t("evolution.detail.report.noChanges") }}
                  </div>
                </div>
                <div>
                  <div class="evo-report-label">{{ t("evolution.detail.report.version") }}</div>
                  <div class="evo-kv">
                    <span>{{ t("evolution.detail.report.base") }}</span>
                    <b>{{ report.version?.base_version || baseVersion || "—" }}</b>
                  </div>
                  <div class="evo-kv">
                    <span>{{ t("evolution.detail.report.candidate") }}</span>
                    <b>{{ report.version?.candidate_version || candidateVersion || "—" }}</b>
                  </div>
                  <div class="evo-kv">
                    <span>{{ t("evolution.detail.report.installed") }}</span>
                    <b>{{ report.version?.installed_version || "—" }}</b>
                  </div>
                </div>
              </div>
            </div>
          </div>
        </template>
      </main>

      <aside class="evo-inspector">
        <div class="evo-card">
          <div class="evo-card-head">
            <div>
              <div class="evo-card-title">{{ t("evolution.detail.inspector.storage") }}</div>
              <div class="evo-card-sub">{{ t("evolution.detail.inspector.storageSub") }}</div>
            </div>
            <span class="evo-chip mono">{{ view.storage.rows.task_state }} rows</span>
          </div>
          <div class="evo-card-body">
            <div v-for="(count, name) in view.storage.rows" :key="name" class="evo-kv">
              <span class="mono">{{ name }}</span>
              <b>{{ count }}</b>
            </div>
            <div class="evo-kv">
              <span>{{ t("evolution.detail.inspector.context") }}</span>
              <b>{{ fmtBytes(view.storage.bytes.context) }}</b>
            </div>
            <div class="evo-kv">
              <span>{{ t("evolution.detail.inspector.stages") }}</span>
              <b>{{ fmtBytes(view.storage.bytes.stage_total) }}</b>
            </div>
            <div class="evo-kv strong">
              <span>{{ t("evolution.detail.inspector.total") }}</span>
              <b>{{ fmtBytes(view.storage.bytes.context_plus_stages) }}</b>
            </div>
            <div class="evo-kv">
              <span>{{ t("evolution.detail.inspector.taskDirs") }}</span>
              <b>0 dirs</b>
            </div>
          </div>
        </div>

        <div class="evo-card">
          <div class="evo-card-head">
            <div>
              <div class="evo-card-title">{{ t("evolution.detail.inspector.stageState") }}</div>
              <div class="evo-card-sub">{{ t("evolution.detail.inspector.stageStateSub") }}</div>
            </div>
          </div>
          <div class="evo-card-body">
            <button
              v-for="name in stageList"
              :key="name"
              class="evo-stage-row compact"
              type="button"
              @click="openRaw(name)"
            >
              <span class="evo-stage-row-name">{{ stageNames[name] }}</span>
              <span class="evo-chip" :class="stageClass(name)">{{ stageStatus(name) }}</span>
              <span class="mono evo-faint">rev {{ stages[name]?.revision ?? "—" }}</span>
            </button>
          </div>
        </div>

        <div class="evo-card">
          <div class="evo-card-head">
            <div>
              <div class="evo-card-title">{{ t("evolution.detail.inspector.actions") }}</div>
              <div class="evo-card-sub">{{ t("evolution.detail.inspector.actionsSub") }}</div>
            </div>
          </div>
          <div class="evo-card-body evo-actions-col">
            <button
              class="evo-btn primary"
              type="button"
              :disabled="!(view.capabilities.start || view.capabilities.retry) || busy"
              @click="view.capabilities.retry ? emit('retry') : emit('start')"
            >
              {{
                view.capabilities.retry
                  ? t("evolution.actions.retry")
                  : t("evolution.actions.start")
              }}
            </button>
            <button
              class="evo-btn danger"
              type="button"
              :disabled="!view.capabilities.cancel || !busy"
              @click="emit('cancel')"
            >
              {{ t("evolution.actions.cancelRun") }}
            </button>
            <button class="evo-btn" type="button" @click="emit('refresh')">
              {{ t("evolution.detail.actions.refresh") }}
            </button>
            <button class="evo-btn" type="button" @click="openRaw('full')">
              {{ t("evolution.detail.actions.raw") }}
            </button>
          </div>
        </div>
      </aside>
    </div>

    <div
      v-if="rawOpen"
      class="evo-raw"
      role="dialog"
      aria-modal="true"
      @click.self="rawOpen = false"
    >
      <div class="evo-raw-panel">
        <div class="evo-raw-head">
          <div>
            <div class="evo-card-title">{{ t("evolution.detail.raw.title") }}</div>
            <div class="evo-card-sub">{{ t("evolution.detail.raw.sub") }}</div>
          </div>
          <div class="evo-hero-actions">
            <select v-model="rawStage" class="evo-select">
              <option v-for="option in rawOptions" :key="option.value" :value="option.value">
                {{ option.label }}
              </option>
            </select>
            <button class="evo-btn" type="button" @click="copyText(rawText, 'raw')">
              {{
                copied === "raw"
                  ? t("evolution.detail.actions.copied")
                  : t("evolution.detail.actions.copy")
              }}
            </button>
            <button class="evo-btn" type="button" @click="rawOpen = false">
              {{ t("evolution.actions.close") }}
            </button>
          </div>
        </div>
        <pre class="evo-raw-code">{{ rawText }}</pre>
      </div>
    </div>
  </section>
</template>

<style scoped>
.evo-detail {
  container-name: evo-detail;
  container-type: inline-size;
  display: flex;
  flex-direction: column;
  gap: 14px;
  min-height: 100%;
  color: var(--text, var(--color-text));
  font-family: var(--sans, inherit);
  font-size: 0.8125rem;
}

.evo-hero {
  padding: 2px 2px 0;
}

.evo-eyebrow {
  color: var(--faint, var(--color-text-subtle));
  font: 10px var(--mono, monospace);
  letter-spacing: 0.12em;
  text-transform: uppercase;
}

.evo-hero-row {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  margin-top: 6px;
}

.evo-title-wrap {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  min-width: 0;
}

.evo-title {
  margin: 0 6px 0 0;
  font-size: 1.25rem;
  line-height: 1.2;
  font-weight: 700;
  letter-spacing: -0.02em;
  word-break: break-all;
}

.evo-meta {
  display: flex;
  align-items: center;
  gap: 7px;
  flex-wrap: wrap;
  margin-top: 7px;
  color: var(--muted, var(--color-text-muted));
  font-size: 0.6875rem;
}

.evo-sep {
  color: var(--faint, var(--color-text-subtle));
}

.evo-hero-actions {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
  justify-content: flex-end;
}

.evo-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  min-height: 32px;
  padding: 0 12px;
  border: 1px solid var(--border, var(--color-border));
  border-radius: 8px;
  background: var(--panel-2, var(--color-surface-2));
  color: var(--text, var(--color-text));
  font: 12px var(--sans, inherit);
  cursor: pointer;
  white-space: nowrap;
}

.evo-btn:hover:not(:disabled) {
  border-color: var(--accent, var(--color-selected-line));
}

.evo-btn:disabled {
  cursor: not-allowed;
  opacity: 0.5;
}

.evo-btn.primary {
  border-color: var(--accent, var(--color-selected-line));
  background: var(--accent, var(--color-selected-line));
  color: var(--bg, var(--color-bg));
  font-weight: 600;
}

.evo-btn.danger {
  border-color: var(--red, var(--color-danger));
  color: var(--red, var(--color-danger));
}

.evo-link {
  border: 0;
  background: transparent;
  color: var(--accent, var(--color-selected-line));
  font: 11px var(--sans, inherit);
  cursor: pointer;
}

.evo-chip {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 2px 7px;
  border: 1px solid var(--border-soft, var(--color-border));
  border-radius: 999px;
  background: var(--panel-2, var(--color-surface-2));
  color: var(--muted, var(--color-text-muted));
  font: 10px var(--mono, monospace);
  white-space: nowrap;
}

.evo-chip.done {
  border-color: color-mix(in srgb, var(--green, var(--color-success)) 45%, transparent);
  background: var(--green-soft, transparent);
  color: var(--green, var(--color-success));
}

.evo-chip.active,
.evo-chip.accent {
  border-color: color-mix(in srgb, var(--accent, var(--color-selected-line)) 45%, transparent);
  background: var(--accent-soft, transparent);
  color: var(--accent, var(--color-selected-line));
}

.evo-chip.warn {
  border-color: color-mix(in srgb, var(--amber, var(--color-warn)) 45%, transparent);
  background: var(--amber-soft, transparent);
  color: var(--amber, var(--color-warn));
}

.evo-chip.danger {
  border-color: color-mix(in srgb, var(--red, var(--color-danger)) 45%, transparent);
  background: var(--red-soft, transparent);
  color: var(--red, var(--color-danger));
}

.evo-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: currentColor;
}

.evo-rail {
  position: relative;
  display: flex;
  justify-content: space-between;
  gap: 4px;
  padding: 10px 12px 12px;
  border: 1px solid var(--border-soft, var(--color-border));
  border-radius: 12px;
  background: var(--panel, var(--color-surface));
}

.evo-rail-line {
  position: absolute;
  top: 27px;
  left: 52px;
  right: 52px;
  height: 1px;
  background: var(--border, var(--color-border));
}

.evo-rail-line i {
  display: block;
  height: 1px;
  background: var(--green, var(--color-success));
  transition: width 0.3s ease;
}

.evo-stage {
  position: relative;
  z-index: 1;
  display: flex;
  flex: 1;
  flex-direction: column;
  align-items: center;
  gap: 4px;
  border: 0;
  background: transparent;
  color: var(--text, var(--color-text));
  cursor: pointer;
  padding: 0 4px;
}

.evo-stage-num {
  display: grid;
  place-items: center;
  width: 34px;
  height: 34px;
  border: 1px solid var(--border, var(--color-border));
  border-radius: 50%;
  background: var(--bg-elevated, var(--color-surface-2));
  color: var(--faint, var(--color-text-subtle));
  font: 12px var(--mono, monospace);
}

.evo-stage.done .evo-stage-num {
  border-color: var(--green, var(--color-success));
  color: var(--green, var(--color-success));
}

.evo-stage.active .evo-stage-num {
  border-color: var(--accent, var(--color-selected-line));
  color: var(--accent, var(--color-selected-line));
  box-shadow: 0 0 0 4px var(--accent-soft, transparent);
}

.evo-stage.danger .evo-stage-num {
  border-color: var(--red, var(--color-danger));
  color: var(--red, var(--color-danger));
}

.evo-stage-name {
  font-size: 0.78125rem;
  font-weight: 600;
}

.evo-stage-metric {
  color: var(--faint, var(--color-text-subtle));
  font: 10px var(--mono, monospace);
  text-align: center;
}

.evo-tabs {
  display: flex;
  gap: 4px;
  padding: 0 4px;
  border-bottom: 1px solid var(--border-soft, var(--color-border));
  overflow-x: auto;
}

.evo-tab {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  padding: 10px 13px 9px;
  border: 0;
  border-bottom: 2px solid transparent;
  background: transparent;
  color: var(--muted, var(--color-text-muted));
  font: 12.5px var(--sans, inherit);
  cursor: pointer;
  white-space: nowrap;
}

.evo-tab.active {
  border-bottom-color: var(--accent, var(--color-selected-line));
  color: var(--text, var(--color-text));
}

.evo-tab-count {
  padding: 1px 6px;
  border-radius: 999px;
  background: var(--panel-3, var(--color-surface-3));
  color: var(--faint, var(--color-text-subtle));
  font: 10px var(--mono, monospace);
}

.evo-grid {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 330px;
  gap: 14px;
  align-items: start;
}

.evo-main {
  display: flex;
  flex-direction: column;
  gap: 12px;
  min-width: 0;
}

.evo-inspector {
  display: flex;
  flex-direction: column;
  gap: 12px;
  position: sticky;
  top: 8px;
}

.evo-kpis {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 10px;
}

.evo-kpis.compact {
  gap: 8px;
  margin-bottom: 12px;
}

.evo-kpi {
  min-width: 0;
  padding: 12px 14px;
  border: 1px solid var(--border-soft, var(--color-border));
  border-radius: 10px;
  background: var(--panel, var(--color-surface));
}

.evo-kpi-value {
  color: var(--text, var(--color-text));
  font: 22px/1.15 var(--mono, monospace);
  font-weight: 700;
  overflow-wrap: anywhere;
}

.evo-kpi-label {
  margin-top: 4px;
  color: var(--muted, var(--color-text-muted));
  font-size: 0.6875rem;
}

.evo-kpi-hint {
  margin-top: 2px;
  color: var(--faint, var(--color-text-subtle));
  font: 9.5px var(--mono, monospace);
}

.evo-kpi.good .evo-kpi-value {
  color: var(--green, var(--color-success));
}

.evo-kpi.bad .evo-kpi-value {
  color: var(--red, var(--color-danger));
}

.evo-two-col {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
  align-items: start;
}

.evo-card {
  min-width: 0;
  border: 1px solid var(--border-soft, var(--color-border));
  border-radius: 12px;
  background: var(--panel, var(--color-surface));
  overflow: hidden;
}

.evo-card-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
  padding: 12px 14px;
  border-bottom: 1px solid var(--border-soft, var(--color-border));
}

.evo-card-title {
  color: var(--text, var(--color-text));
  font-size: 0.78125rem;
  font-weight: 650;
}

.evo-card-sub {
  margin-top: 2px;
  color: var(--faint, var(--color-text-subtle));
  font-size: 0.65625rem;
}

.evo-card-body {
  padding: 12px 14px;
}

.evo-stage-row {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1.2fr) auto auto;
  gap: 10px;
  align-items: center;
  width: 100%;
  padding: 8px 0;
  border: 0;
  border-top: 1px solid var(--border-soft, var(--color-border));
  background: transparent;
  color: var(--text, var(--color-text));
  text-align: left;
  cursor: pointer;
}

.evo-stage-row:first-child {
  border-top: 0;
}

.evo-stage-row.compact {
  grid-template-columns: minmax(0, 1fr) auto auto;
}

.evo-stage-row-name {
  font-size: 0.75rem;
}

.evo-stage-row-note {
  color: var(--faint, var(--color-text-subtle));
  font-size: 0.65625rem;
}

.evo-stage-row-size {
  color: var(--faint, var(--color-text-subtle));
  font-size: 0.625rem;
}

.evo-kv {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 12px;
  padding: 6px 0;
  border-bottom: 1px dashed var(--border-soft, var(--color-border));
}

.evo-kv:last-child {
  border-bottom: 0;
}

.evo-kv > span {
  color: var(--muted, var(--color-text-muted));
  font-size: 0.6875rem;
}

.evo-kv > b {
  color: var(--text, var(--color-text));
  font-size: 0.71875rem;
  font-weight: 600;
  text-align: right;
  overflow-wrap: anywhere;
}

.evo-kv.strong > b {
  color: var(--green, var(--color-success));
}

.evo-meta-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  column-gap: 24px;
}

.evo-table-wrap {
  padding: 4px 8px 8px;
  overflow-x: auto;
}

.evo-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 0.6875rem;
}

.evo-table th {
  padding: 7px 8px;
  border-bottom: 1px solid var(--border, var(--color-border));
  color: var(--faint, var(--color-text-subtle));
  font: 10px var(--mono, monospace);
  text-align: left;
  white-space: nowrap;
}

.evo-table td {
  padding: 8px;
  border-bottom: 1px solid var(--border-soft, var(--color-border));
  color: var(--text, var(--color-text));
  vertical-align: top;
}

.evo-table tr:last-child td {
  border-bottom: 0;
}

.evo-clamp {
  max-width: 420px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.evo-empty {
  padding: 18px 8px;
  color: var(--faint, var(--color-text-subtle));
  font-size: 0.6875rem;
  text-align: center;
}

.evo-toolbar {
  display: flex;
  align-items: center;
  gap: 7px;
  flex-wrap: wrap;
  padding: 2px 0;
}

.evo-toolbar-label {
  color: var(--faint, var(--color-text-subtle));
  font: 10px var(--mono, monospace);
}

.evo-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 5px 9px;
  border: 1px solid var(--border, var(--color-border));
  border-radius: 7px;
  background: var(--panel, var(--color-surface));
  color: var(--muted, var(--color-text-muted));
  font: 10.5px var(--mono, monospace);
  cursor: pointer;
}

.evo-pill.active {
  border-color: var(--accent, var(--color-selected-line));
  background: var(--accent-soft, transparent);
  color: var(--accent, var(--color-selected-line));
}

.evo-pill > span {
  color: var(--faint, var(--color-text-subtle));
}

.evo-record {
  padding: 10px 0;
  border-top: 1px solid var(--border-soft, var(--color-border));
}

.evo-record:first-child {
  border-top: 0;
  padding-top: 0;
}

.evo-record-head {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.evo-record-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
  margin-top: 7px;
}

.evo-record-grid p {
  margin: 3px 0 0;
  color: var(--muted, var(--color-text-muted));
  font-size: 0.6875rem;
  line-height: 1.55;
}

.evo-record-note {
  margin-top: 7px;
  padding: 7px 9px;
  border-left: 2px solid var(--accent, var(--color-selected-line));
  background: var(--bg-elevated, var(--color-surface-2));
  color: var(--muted, var(--color-text-muted));
  font-size: 0.6875rem;
  line-height: 1.55;
}

.evo-cluster {
  padding: 9px 0;
  border-top: 1px solid var(--border-soft, var(--color-border));
}

.evo-cluster:first-child {
  border-top: 0;
  padding-top: 0;
}

.evo-cluster-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.evo-cluster p {
  margin: 4px 0;
  color: var(--muted, var(--color-text-muted));
  font-size: 0.6875rem;
  line-height: 1.55;
}

.evo-patch {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr);
  gap: 4px 8px;
  padding: 7px 0;
  border-top: 1px solid var(--border-soft, var(--color-border));
}

.evo-patch:first-child {
  border-top: 0;
}

.evo-patch .evo-faint {
  grid-column: 2;
}

.evo-patch-file {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.evo-files {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
  margin-top: 10px;
  padding-top: 9px;
  border-top: 1px solid var(--border-soft, var(--color-border));
}

.evo-file {
  padding: 2px 6px;
  border: 1px solid var(--border-soft, var(--color-border));
  border-radius: 4px;
  color: var(--muted, var(--color-text-muted));
  font-size: 0.59375rem;
}

.evo-callout {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 11px 13px;
  border: 1px solid var(--border, var(--color-border));
  border-left: 3px solid var(--accent, var(--color-selected-line));
  border-radius: 8px;
  background: var(--bg-elevated, var(--color-surface-2));
  color: var(--muted, var(--color-text-muted));
  font-size: 0.71875rem;
  line-height: 1.55;
}

.evo-callout.warn {
  border-left-color: var(--amber, var(--color-warn));
  color: var(--amber, var(--color-warn));
}

.evo-check {
  display: grid;
  grid-template-columns: 16px minmax(0, 1fr);
  gap: 2px 7px;
  padding: 6px 0;
  border-top: 1px solid var(--border-soft, var(--color-border));
}

.evo-check:first-child {
  border-top: 0;
}

.evo-check .evo-faint {
  grid-column: 2;
  font-size: 0.625rem;
  overflow-wrap: anywhere;
}

.evo-check-icon {
  color: var(--green, var(--color-success));
}

.evo-check-icon.bad {
  color: var(--red, var(--color-danger));
}

.evo-actions-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.evo-actions-col {
  display: flex;
  flex-direction: column;
  gap: 7px;
}

.evo-report-outcome {
  margin: 4px 0 18px;
  padding: 14px 16px;
  border: 1px solid var(--border-soft, var(--color-border));
  border-left: 3px solid var(--accent, var(--color-selected-line));
  border-radius: 8px;
  background: var(--panel-2, var(--color-surface-2));
}

.evo-report-outcome-label {
  margin-bottom: 8px;
  color: var(--accent, var(--color-selected-line));
  font: 600 0.72rem/1.4 var(--mono, monospace);
  letter-spacing: 0.08em;
  text-transform: uppercase;
}

.evo-report-outcome-list {
  margin: 0;
  padding-left: 1.1em;
  color: var(--text, var(--color-text));
  font-size: 0.95rem;
  line-height: 1.65;
}

.evo-report-outcome-list li + li {
  margin-top: 4px;
}

.evo-report-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 16px;
}

.evo-report-label {
  margin-bottom: 8px;
  color: var(--muted, var(--color-text-muted));
  font: 600 0.72rem/1.4 var(--mono, monospace);
  letter-spacing: 0.08em;
  text-transform: uppercase;
}

.evo-report-item {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 8px 0;
  border-top: 1px solid var(--border-soft, var(--color-border));
  font-size: 0.82rem;
  line-height: 1.45;
}

.evo-report-grid .evo-empty {
  margin-top: 8px;
  padding: 14px 16px;
  border: 1px solid var(--border-soft, var(--color-border));
  border-radius: 8px;
  background: var(--panel-2, var(--color-surface-2));
  color: var(--text, var(--color-text));
  font-size: 0.92rem;
  font-weight: 500;
  line-height: 1.6;
  text-align: left;
}

.evo-report-item:first-of-type {
  border-top: 0;
}

.evo-faint {
  color: var(--faint, var(--color-text-subtle));
}

.evo-wrap {
  overflow-wrap: anywhere;
}

.evo-raw {
  position: fixed;
  inset: 0;
  z-index: 40;
  display: flex;
  justify-content: flex-end;
  background: rgba(0, 0, 0, 0.45);
}

.evo-raw-panel {
  display: flex;
  flex-direction: column;
  width: min(760px, 92vw);
  height: 100%;
  border-left: 1px solid var(--border, var(--color-border));
  background: var(--bg-elevated, var(--color-surface-2));
  box-shadow: -20px 0 50px rgba(0, 0, 0, 0.35);
}

.evo-raw-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  padding: 14px 16px;
  border-bottom: 1px solid var(--border-soft, var(--color-border));
}

.evo-select {
  height: 30px;
  padding: 0 8px;
  border: 1px solid var(--border, var(--color-border));
  border-radius: 7px;
  background: var(--panel, var(--color-surface));
  color: var(--text, var(--color-text));
  font: 11px var(--mono, monospace);
}

.evo-raw-code {
  flex: 1;
  min-width: 0;
  margin: 0;
  padding: 14px 16px;
  overflow: auto;
  color: var(--muted, var(--color-text-muted));
  font: 10.5px/1.6 var(--mono, monospace);
  overflow-wrap: anywhere;
  white-space: pre-wrap;
  word-break: break-word;
}

@container evo-detail (max-width: 1120px) {
  .evo-grid {
    grid-template-columns: minmax(0, 1fr);
  }

  .evo-inspector {
    position: static;
    display: grid;
    grid-template-columns: repeat(3, minmax(0, 1fr));
  }
}

@container evo-detail (max-width: 960px) {
  .evo-kpis,
  .evo-report-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .evo-two-col {
    grid-template-columns: minmax(0, 1fr);
  }

  .evo-inspector {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .evo-stage-row {
    grid-template-columns: minmax(0, 1fr) auto auto;
  }

  .evo-stage-row-note {
    display: none;
  }
}

@container evo-detail (max-width: 720px) {
  .evo-hero-row {
    flex-direction: column;
    gap: 8px;
  }

  .evo-hero-actions {
    justify-content: flex-start;
  }

  .evo-stage-metric {
    display: none;
  }

  .evo-stage-name {
    font-size: 0.6875rem;
  }

  .evo-stage {
    padding: 0 2px;
  }

  .evo-rail {
    gap: 2px;
    padding-right: 6px;
    padding-left: 6px;
  }

  .evo-rail-line {
    right: 32px;
    left: 32px;
  }

  .evo-kpis {
    gap: 8px;
  }

  .evo-kpi {
    padding: 10px 12px;
  }

  .evo-kpi-value {
    font-size: 1.25rem;
  }
}

@container evo-detail (max-width: 540px) {
  .evo-kpis,
  .evo-report-grid,
  .evo-inspector {
    grid-template-columns: minmax(0, 1fr);
  }

  .evo-rail {
    justify-content: flex-start;
    overflow-x: auto;
  }

  .evo-rail-line {
    display: none;
  }

  .evo-stage {
    flex: 0 0 64px;
  }

  .evo-tabs {
    padding: 0;
  }

  .evo-tab {
    padding: 10px 9px 9px;
  }

  .evo-title {
    font-size: 1.0625rem;
  }
}

@media (max-width: 1180px) {
  .evo-grid {
    grid-template-columns: minmax(0, 1fr);
  }

  .evo-inspector {
    position: static;
    display: grid;
    grid-template-columns: repeat(3, minmax(0, 1fr));
  }
}

@media (max-width: 900px) {
  .evo-kpis,
  .evo-inspector,
  .evo-report-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .evo-two-col {
    grid-template-columns: minmax(0, 1fr);
  }

  .evo-stage-metric {
    display: none;
  }
}
</style>
