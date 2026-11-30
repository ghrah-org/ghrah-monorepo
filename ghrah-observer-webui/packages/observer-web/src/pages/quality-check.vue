<!--
SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>

SPDX-License-Identifier: Apache-2.0
-->

<script setup lang="ts">
import type { QualityCheckSummaryView } from "@ghrah/protocol";
import { useProjectsStore } from "@ghrah/observer-core";
import { computed, onMounted, ref, watch } from "vue";
import { useI18n } from "vue-i18n";
import QualityReport from "@/components/quality/quality-report.vue";
import QualityStageStepper from "@/components/quality/quality-stage-stepper.vue";
import BaseModal from "@/components/ui/base-modal.vue";
import UiButton from "@/components/ui/button.vue";
import UiTextField from "@/components/ui/text-field.vue";
import { useQualityCheck } from "@/composables/useQualityCheck";

const emit = defineEmits<{ close: [] }>();
const { t } = useI18n();

const FILTERS = ["all", "pending", "active", "done", "abnormal"] as const;
type QualityFilter = (typeof FILTERS)[number];

const quality = useQualityCheck();
const projects = useProjectsStore();
const queryProjectId = new URLSearchParams(window.location.search).get("project");
const projectId = computed(() => projects.activeProjectId ?? queryProjectId);
const projectName = computed(() => projects.activeProject?.name ?? "");
const selectedId = ref<string | null>(null);
const filter = ref<QualityFilter>("all");
const createOpen = ref(false);
const submitting = ref(false);
const form = ref({
  packagePath: "",
  skill: "",
  modelEndpoint: "",
  maxTurns: "12",
  maxToolCalls: "40",
  autoStart: false,
});

const ACTIVE = new Set(["queued", "running"]);
const ABNORMAL = new Set(["failed", "interrupted", "stale"]);

const filteredTasks = computed(() => {
  const tasks = quality.tasks.value;
  if (filter.value === "pending") return tasks.filter((task) => task.state === "pending");
  if (filter.value === "active") return tasks.filter((task) => ACTIVE.has(task.state));
  if (filter.value === "done") return tasks.filter((task) => task.state === "done");
  if (filter.value === "abnormal") return tasks.filter((task) => ABNORMAL.has(task.state));
  return tasks;
});

const selectedTask = computed(
  () => quality.tasks.value.find((task) => task.check_id === selectedId.value) ?? null,
);
const selectedStatus = computed(() =>
  selectedId.value ? quality.statuses.value[selectedId.value] : undefined,
);
const selectedReport = computed(() =>
  selectedId.value ? quality.reports.value[selectedId.value] : undefined,
);
const canStart = computed(
  () => selectedTask.value?.state === "pending" || selectedTask.value?.state === "interrupted",
);

const engineInfo = computed(() => {
  const fromStatus = selectedStatus.value?.engine;
  if (fromStatus?.model) return fromStatus;
  return selectedReport.value?.engine ?? null;
});

const counts = computed(() => ({
  total: quality.tasks.value.length,
  visible: filteredTasks.value.length,
}));

watch(
  () => quality.activeTasks.value.length,
  (active) => {
    if (active > 0) quality.startPolling();
    else quality.stopPolling();
  },
);

async function loadProject(project: string | null): Promise<void> {
  selectedId.value = null;
  if (!project) return;
  await quality.connect(project);
  selectedId.value = quality.tasks.value[0]?.check_id ?? null;
  if (selectedId.value) await ensureReport(selectedId.value);
}

onMounted(async () => {
  await loadProject(projectId.value);
});

watch(projectId, async (next) => {
  await loadProject(next);
});

async function ensureReport(checkId: string): Promise<void> {
  const task = quality.tasks.value.find((item) => item.check_id === checkId);
  if (task?.state === "done" && !quality.reports.value[checkId]) {
    await quality.fetchReport(checkId);
  }
}

async function selectTask(checkId: string): Promise<void> {
  selectedId.value = checkId;
  await ensureReport(checkId);
}

function stateLabel(state: QualityCheckSummaryView["state"]): string {
  return t(`quality.state.${state}`);
}

function formatTime(value: string | null | undefined): string {
  if (!value) return "—";
  return new Date(value).toLocaleString();
}

function verdictLabel(verdict: string | null): string {
  return verdict ? t(`quality.verdict.${verdict}`) : "";
}

async function startSelected(): Promise<void> {
  if (!selectedId.value) return;
  const ok = await quality.start(selectedId.value);
  if (ok) quality.startPolling();
}

async function openCreate(): Promise<void> {
  form.value.packagePath = quality.root.value;
  createOpen.value = true;
}

async function submitCreate(): Promise<void> {
  if (submitting.value) return;
  submitting.value = true;
  const created = await quality.create({
    package: form.value.packagePath,
    skill: form.value.skill.trim() || null,
    model_endpoint: form.value.modelEndpoint.trim() || null,
    max_turns: Number(form.value.maxTurns) || null,
    max_tool_calls: Number(form.value.maxToolCalls) || null,
    auto_start: form.value.autoStart,
  });
  submitting.value = false;
  if (!created) return;
  createOpen.value = false;
  selectedId.value = created.check_id;
  if (created.state === "done") await ensureReport(created.check_id);
}

function backToWorkbench(): void {
  emit("close");
}
</script>

<template>
  <div class="quality-page">
    <header class="quality-header">
      <UiButton variant="ghost" size="sm" @click="backToWorkbench">
        ← {{ t("quality.back") }}
      </UiButton>
      <div class="quality-brand">
        <span class="quality-brand-mark" aria-hidden="true">{{ t("quality.brandMark") }}</span>
        <span>
          <span class="quality-brand-name">{{ t("quality.title") }}</span>
          <span class="quality-brand-sub">{{ t("quality.eyebrow") }}</span>
        </span>
      </div>
      <span v-if="projectName" class="quality-project"
        >{{ t("quality.project.label") }}: {{ projectName }}</span
      >
      <div class="quality-header-actions">
        <UiButton variant="secondary" size="sm" @click="quality.refresh()">
          {{ t("quality.refresh") }}
        </UiButton>
        <UiButton variant="primary" size="sm" :disabled="!projectId" @click="openCreate">
          {{ t("quality.create") }}
        </UiButton>
      </div>
    </header>

    <p v-if="!projectId" class="quality-notice">{{ t("quality.project.required") }}</p>
    <p v-else-if="!quality.connected.value" class="quality-notice">
      {{ t("quality.notConnected") }}
    </p>
    <p v-else-if="quality.error.value" class="quality-notice is-error">{{ quality.error.value }}</p>

    <div class="quality-shell">
      <aside class="quality-list">
        <div class="quality-list-head">
          <div class="quality-list-title">
            <strong>{{ t("quality.list.title") }}</strong>
            <span class="quality-mono">{{ counts.visible }} / {{ counts.total }}</span>
          </div>
          <div class="quality-filters">
            <button
              v-for="key in FILTERS"
              :key="key"
              type="button"
              :class="['quality-filter', { 'is-on': filter === key }]"
              @click="filter = key"
            >
              {{ t(`quality.filter.${key}`) }}
            </button>
          </div>
        </div>
        <p v-if="quality.loading.value" class="quality-muted">{{ t("common.loading") }}</p>
        <p v-else-if="filteredTasks.length === 0" class="quality-muted">{{ t("quality.empty") }}</p>
        <ul class="quality-cards">
          <li v-for="task in filteredTasks" :key="task.check_id">
            <button
              type="button"
              :class="['quality-card', { 'is-on': task.check_id === selectedId }]"
              @click="selectTask(task.check_id)"
            >
              <span class="quality-card-main">
                <span class="quality-card-skill">{{ task.target_skill }}</span>
                <span :class="['quality-chip', `is-${task.state}`]">{{
                  stateLabel(task.state)
                }}</span>
                <span class="quality-card-time">{{ formatTime(task.created_at) }}</span>
              </span>
              <span class="quality-card-meta">
                <span class="quality-mono">{{ task.check_id }}</span>
                <span v-if="task.verdict" class="quality-chip is-verdict">
                  {{ verdictLabel(task.verdict) }}
                </span>
                <span v-if="task.attempts > 0" class="quality-chip is-muted">
                  {{ t("quality.attempts", { count: task.attempts }) }}
                </span>
              </span>
            </button>
          </li>
        </ul>
      </aside>

      <section class="quality-detail">
        <p v-if="!selectedTask" class="quality-muted quality-detail-empty">
          {{ t("quality.noSelection") }}
        </p>
        <template v-else>
          <div class="quality-detail-head">
            <div>
              <h1 class="quality-detail-title">{{ selectedTask.target_skill }}</h1>
              <p class="quality-mono quality-detail-sub">
                {{ selectedTask.ability }} · {{ selectedTask.check_id }}
              </p>
              <div class="quality-chips">
                <span :class="['quality-chip', `is-${selectedTask.state}`]">
                  {{ stateLabel(selectedTask.state) }}
                </span>
                <span v-if="selectedTask.attempts > 0" class="quality-chip is-muted">
                  {{ t("quality.attempts", { count: selectedTask.attempts }) }}
                </span>
                <span class="quality-chip is-muted">{{ t("quality.reproducible") }}</span>
              </div>
            </div>
            <div class="quality-detail-actions">
              <UiButton variant="secondary" size="sm" @click="selectTask(selectedTask.check_id)">
                {{ t("quality.refreshOne") }}
              </UiButton>
              <UiButton variant="primary" size="sm" :disabled="!canStart" @click="startSelected">
                {{ t("quality.start") }}
              </UiButton>
            </div>
          </div>

          <div v-if="selectedStatus?.error" class="quality-error">
            <span class="quality-mono">{{ selectedStatus.error.code }}</span>
            <span>{{ selectedStatus.error.detail }}</span>
          </div>

          <div class="quality-grid">
            <section class="quality-card-panel">
              <h2 class="quality-panel-title">{{ t("quality.execution") }}</h2>
              <QualityStageStepper :task="selectedTask" :status="selectedStatus" />
              <dl class="quality-kv">
                <dt>{{ t("quality.kv.created") }}</dt>
                <dd>{{ formatTime(selectedTask.created_at) }}</dd>
                <dt>{{ t("quality.kv.started") }}</dt>
                <dd>{{ formatTime(selectedStatus?.started_at) }}</dd>
                <dt>{{ t("quality.kv.finished") }}</dt>
                <dd>{{ formatTime(selectedStatus?.finished_at ?? selectedTask.finished_at) }}</dd>
                <dt>{{ t("quality.kv.attempts") }}</dt>
                <dd>{{ selectedTask.attempts }}</dd>
              </dl>
            </section>
            <section class="quality-card-panel">
              <h2 class="quality-panel-title">{{ t("quality.engine.title") }}</h2>
              <dl v-if="engineInfo" class="quality-kv">
                <dt>{{ t("quality.kv.model") }}</dt>
                <dd class="quality-mono">{{ engineInfo.model }}</dd>
                <dt>{{ t("quality.kv.turns") }}</dt>
                <dd>{{ engineInfo.turns }}</dd>
                <dt>{{ t("quality.kv.toolCalls") }}</dt>
                <dd>{{ engineInfo.tool_calls }}</dd>
                <dt>{{ t("quality.kv.tokens") }}</dt>
                <dd class="quality-mono">
                  {{ engineInfo.input_tokens }} in /
                  {{ engineInfo.output_tokens }}
                  out
                </dd>
              </dl>
              <p v-else class="quality-muted">{{ t("quality.engine.notStarted") }}</p>
              <p class="quality-note">{{ t("quality.createNotRun") }}</p>
            </section>
          </div>

          <section class="quality-card-panel">
            <h2 class="quality-panel-title">{{ t("quality.report.title") }}</h2>
            <template v-if="selectedReport">
              <QualityReport :report="selectedReport" />
            </template>
            <p v-else-if="selectedTask.state === 'done'" class="quality-muted">
              {{ t("quality.report.loading") }}
            </p>
            <p v-else class="quality-muted">{{ t("quality.report.pending") }}</p>
          </section>
        </template>
      </section>
    </div>

    <BaseModal
      v-if="createOpen"
      :title="t('quality.createTitle')"
      size="md"
      @request-close="createOpen = false"
    >
      <label class="quality-field">
        <span>{{ t("quality.form.package") }}</span>
        <UiTextField v-model="form.packagePath" :placeholder="t('quality.form.packageHint')" />
      </label>
      <label class="quality-field">
        <span>{{ t("quality.form.skill") }}</span>
        <UiTextField v-model="form.skill" :placeholder="t('quality.form.skillHint')" />
      </label>
      <label class="quality-field">
        <span>{{ t("quality.form.model") }}</span>
        <UiTextField v-model="form.modelEndpoint" :placeholder="t('quality.form.modelHint')" />
      </label>
      <div class="quality-field-row">
        <label class="quality-field">
          <span>{{ t("quality.form.maxTurns") }}</span>
          <UiTextField v-model="form.maxTurns" type="number" />
        </label>
        <label class="quality-field">
          <span>{{ t("quality.form.maxToolCalls") }}</span>
          <UiTextField v-model="form.maxToolCalls" type="number" />
        </label>
      </div>
      <label class="quality-check">
        <input v-model="form.autoStart" type="checkbox" />
        <span>{{ t("quality.form.autoStart") }}</span>
      </label>
      <p class="quality-note">{{ t("quality.form.autoStartHint") }}</p>
      <template #footer>
        <UiButton variant="secondary" size="sm" @click="createOpen = false">
          {{ t("common.cancel") }}
        </UiButton>
        <UiButton variant="primary" size="sm" :disabled="submitting" @click="submitCreate">
          {{ submitting ? t("common.saving") : t("common.create") }}
        </UiButton>
      </template>
    </BaseModal>
  </div>
</template>

<style scoped>
.quality-page {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
  background: var(--color-bg);
  color: var(--color-text);
}

.quality-header {
  display: flex;
  gap: var(--spacing-3);
  align-items: center;
  padding: var(--spacing-2) var(--spacing-4);
  border-bottom: 1px solid var(--color-border);
  background: var(--color-surface);
}

.quality-brand {
  display: flex;
  gap: var(--spacing-2);
  align-items: center;
}

.quality-brand-mark {
  display: grid;
  place-items: center;
  width: 1.5rem;
  height: 1.5rem;
  border-radius: var(--radius-md);
  background: var(--color-selected);
  color: var(--color-text);
  font-size: var(--font-ui-note);
  font-weight: 600;
}

.quality-brand-name {
  display: block;
  font-size: var(--font-ui-body);
  font-weight: 600;
}

.quality-brand-sub {
  display: block;
  color: var(--color-text-subtle);
  font-size: var(--font-ui-eyebrow);
  letter-spacing: 0.08em;
  text-transform: uppercase;
}

.quality-project {
  margin-left: auto;
  padding: 0 0.5rem;
  border: 1px solid var(--color-border);
  border-radius: 999px;
  color: var(--color-text-muted);
  font-size: var(--font-ui-eyebrow);
}

.quality-header-actions {
  display: flex;
  gap: var(--spacing-2);
  margin-left: var(--spacing-2);
}

.quality-notice {
  margin: 0;
  padding: var(--spacing-2) var(--spacing-4);
  border-bottom: 1px solid var(--color-border);
  background: var(--color-surface-2);
  color: var(--color-text-muted);
  font-size: var(--font-ui-note);
}

.quality-notice.is-error {
  color: var(--color-danger);
}

.quality-shell {
  display: grid;
  grid-template-columns: 22rem minmax(0, 1fr);
  flex: 1;
  min-height: 0;
}

.quality-list {
  display: flex;
  flex-direction: column;
  min-height: 0;
  border-right: 1px solid var(--color-border);
  background: var(--color-surface);
}

.quality-list-head {
  padding: var(--spacing-3) var(--spacing-3) var(--spacing-2);
  border-bottom: 1px solid var(--color-border);
}

.quality-list-title {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  font-size: var(--font-ui-note);
}

.quality-filters {
  display: flex;
  flex-wrap: wrap;
  gap: 0.375rem;
  margin-top: var(--spacing-2);
}

.quality-filter {
  padding: 0.125rem 0.5rem;
  border: 1px solid var(--color-border);
  border-radius: 999px;
  background: transparent;
  color: var(--color-text-muted);
  font-size: var(--font-ui-eyebrow);
  cursor: pointer;
}

.quality-filter.is-on {
  border-color: var(--color-action);
  color: var(--color-text);
}

.quality-cards {
  flex: 1;
  min-height: 0;
  margin: 0;
  padding: var(--spacing-2);
  overflow-y: auto;
  list-style: none;
}

.quality-card {
  display: flex;
  flex-direction: column;
  gap: 0.25rem;
  width: 100%;
  margin-bottom: 0.375rem;
  padding: var(--spacing-2);
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  background: var(--color-surface-2);
  color: var(--color-text);
  text-align: left;
  cursor: pointer;
}

.quality-card.is-on {
  border-color: var(--color-action);
}

.quality-card-main {
  display: flex;
  gap: var(--spacing-2);
  align-items: center;
}

.quality-card-skill {
  overflow: hidden;
  font-size: var(--font-ui-note);
  font-weight: 600;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.quality-card-time,
.quality-muted {
  color: var(--color-text-subtle);
  font-size: var(--font-ui-eyebrow);
}

.quality-card-time {
  margin-left: auto;
}

.quality-card-meta {
  display: flex;
  gap: var(--spacing-2);
  align-items: center;
  color: var(--color-text-subtle);
}

.quality-chip {
  padding: 0 0.375rem;
  border-radius: 999px;
  background: var(--color-selected);
  color: var(--color-text-muted);
  font-size: var(--font-ui-eyebrow);
}

.quality-chip.is-running,
.quality-chip.is-queued {
  color: var(--color-warn);
}

.quality-chip.is-done {
  color: var(--color-success);
}

.quality-chip.is-failed {
  color: var(--color-danger);
}

.quality-chip.is-pending,
.quality-chip.is-muted,
.quality-chip.is-verdict {
  color: var(--color-text-subtle);
}

.quality-detail {
  min-height: 0;
  padding: var(--spacing-4);
  overflow-y: auto;
}

.quality-detail-empty {
  display: grid;
  place-items: center;
  height: 100%;
}

.quality-detail-head {
  display: flex;
  gap: var(--spacing-3);
  align-items: flex-start;
  justify-content: space-between;
}

.quality-detail-title {
  margin: 0;
  font-size: 1.25rem;
  font-weight: 600;
}

.quality-detail-sub {
  margin: 0.25rem 0 0;
  color: var(--color-text-subtle);
}

.quality-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 0.375rem;
  margin-top: var(--spacing-2);
}

.quality-detail-actions {
  display: flex;
  gap: var(--spacing-2);
}

.quality-grid {
  display: grid;
  grid-template-columns: minmax(0, 1.15fr) minmax(0, 0.85fr);
  gap: var(--spacing-3);
  margin-top: var(--spacing-3);
}

.quality-card-panel {
  margin-top: var(--spacing-3);
  padding: var(--spacing-3);
  border: 1px solid var(--color-border);
  border-radius: var(--radius-lg);
  background: var(--color-surface);
}

.quality-panel-title {
  margin: 0 0 var(--spacing-2);
  color: var(--color-text-subtle);
  font-size: var(--font-ui-eyebrow);
  font-weight: 600;
  letter-spacing: 0.08em;
  text-transform: uppercase;
}

.quality-kv {
  display: grid;
  grid-template-columns: 6rem minmax(0, 1fr);
  gap: 0.25rem var(--spacing-2);
  margin: var(--spacing-3) 0 0;
  font-size: var(--font-ui-note);
}

.quality-kv dt {
  color: var(--color-text-subtle);
  font-family: var(--font-ui-code);
  font-size: var(--font-ui-eyebrow);
}

.quality-kv dd {
  margin: 0;
  overflow-wrap: anywhere;
}

.quality-mono {
  font-family: var(--font-ui-code);
  font-size: var(--font-ui-eyebrow);
}

.quality-note {
  margin: var(--spacing-2) 0 0;
  color: var(--color-text-subtle);
  font-size: var(--font-ui-eyebrow);
}

.quality-error {
  display: flex;
  gap: var(--spacing-2);
  margin-top: var(--spacing-3);
  padding: var(--spacing-2) var(--spacing-3);
  border: 1px solid var(--color-danger);
  border-radius: var(--radius-md);
  color: var(--color-danger);
  font-size: var(--font-ui-note);
}

.quality-field {
  display: flex;
  flex-direction: column;
  gap: 0.25rem;
  margin-bottom: var(--spacing-3);
  font-size: var(--font-ui-note);
  color: var(--color-text-muted);
}

.quality-field-row {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: var(--spacing-3);
}

.quality-check {
  display: flex;
  gap: var(--spacing-2);
  align-items: center;
  color: var(--color-text-muted);
  font-size: var(--font-ui-note);
}
</style>
