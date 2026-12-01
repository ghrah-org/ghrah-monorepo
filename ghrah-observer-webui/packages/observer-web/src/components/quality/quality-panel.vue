<!--
SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>

SPDX-License-Identifier: Apache-2.0
-->

<script setup lang="ts">
import type { QualityCheckSummaryView } from "@ghrah/protocol";
import { useProjectsStore } from "@ghrah/observer-core";
import { computed, onMounted, ref, watch } from "vue";
import { useI18n } from "vue-i18n";
import QualityCreateDialog from "@/components/quality/quality-create-dialog.vue";
import QualityReport from "@/components/quality/quality-report.vue";
import QualityStageStepper from "@/components/quality/quality-stage-stepper.vue";
import UiButton from "@/components/ui/button.vue";
import {
  type CreateQualityTaskInput,
  type QualityEndpointOption,
  type QualitySkillOption,
  useQualityCheck,
} from "@/composables/useQualityCheck";

const props = defineProps<{ projectId: string }>();
const { t } = useI18n();
const projects = useProjectsStore();
const quality = useQualityCheck();

const FILTERS = ["all", "pending", "active", "done", "abnormal"] as const;
type QualityFilter = (typeof FILTERS)[number];

const selectedId = ref<string | null>(null);
const filter = ref<QualityFilter>("all");
const dialogOpen = ref(false);
const optionsLoading = ref(false);
const submitting = ref(false);
const endpoints = ref<QualityEndpointOption[]>([]);
const skills = ref<QualitySkillOption[]>([]);
const flash = ref("");
const busyAction = ref<"" | "start" | "retry">("");
let flashTimer: ReturnType<typeof setTimeout> | undefined;

const ACTIVE = new Set(["queued", "running"]);
const ABNORMAL = new Set(["failed", "cancelled", "interrupted", "stale"]);

const projectName = computed(() => projects.projects.get(props.projectId)?.name ?? props.projectId);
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
const canRetry = computed(() => selectedTask.value?.state === "failed");
const canCancel = computed(() => {
  const state = selectedTask.value?.state;
  return state === "pending" || state === "queued" || state === "running";
});
const engineInfo = computed(() => {
  const fromStatus = selectedStatus.value?.engine;
  if (fromStatus?.model) return fromStatus;
  return selectedReport.value?.engine ?? null;
});
const counts = computed(() => ({
  visible: filteredTasks.value.length,
  total: quality.tasks.value.length,
}));

watch(
  () => props.projectId,
  () => void loadProject(),
);

watch(
  () => quality.activeTasks.value.length,
  (active) => {
    if (active > 0) quality.startPolling();
    else quality.stopPolling();
  },
);

onMounted(() => void loadProject());

async function loadProject(): Promise<void> {
  selectedId.value = null;
  if (!props.projectId) return;
  await quality.connect(props.projectId);
  selectedId.value = quality.tasks.value[0]?.check_id ?? null;
  if (selectedId.value) await ensureReport(selectedId.value);
}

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

function showFlash(message: string): void {
  flash.value = message;
  if (flashTimer) clearTimeout(flashTimer);
  flashTimer = setTimeout(() => {
    flash.value = "";
  }, 4000);
}

function optimisticQueued(checkId: string): void {
  // 启动/重试的后端请求要先重新读包取证，可能不快；先把界面切到"排队中"，
  // 让点击立刻有反馈，失败时再用 refresh() 回滚到真实状态。
  quality.tasks.value = quality.tasks.value.map((task) =>
    task.check_id === checkId ? { ...task, state: "queued" } : task,
  );
  const current = quality.statuses.value[checkId];
  if (current) {
    quality.statuses.value = {
      ...quality.statuses.value,
      [checkId]: { ...current, state: "queued" },
    };
  }
}

async function runAction(kind: "start" | "retry"): Promise<void> {
  if (!selectedId.value || busyAction.value) return;
  const checkId = selectedId.value;
  busyAction.value = kind;
  optimisticQueued(checkId);
  showFlash(
    t(kind === "start" ? "quality.flash.starting" : "quality.flash.retrying", { id: checkId }),
  );

  const ok = await quality.start(checkId);
  busyAction.value = "";
  if (ok) {
    quality.startPolling();
    showFlash(
      t(kind === "start" ? "quality.flash.started" : "quality.flash.retried", { id: checkId }),
    );
  } else {
    await quality.refresh();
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
  const ok = await quality.cancel(selectedId.value);
  if (ok) {
    quality.stopPolling();
    showFlash(t("quality.flash.cancelled", { id: selectedId.value }));
  }
}

async function openCreate(): Promise<void> {
  dialogOpen.value = true;
  if (endpoints.value.length > 0 && skills.value.length > 0) return;
  optionsLoading.value = true;
  try {
    const [loadedEndpoints, loadedSkills] = await Promise.all([
      quality.loadEndpoints(),
      quality.loadSkills(),
    ]);
    endpoints.value = loadedEndpoints;
    skills.value = loadedSkills;
  } catch (cause) {
    quality.error.value = cause instanceof Error ? cause.message : String(cause);
  } finally {
    optionsLoading.value = false;
  }
}

async function submitCreate(input: CreateQualityTaskInput): Promise<void> {
  if (submitting.value) return;
  submitting.value = true;
  const created = await quality.create(input);
  submitting.value = false;
  if (!created) return;
  dialogOpen.value = false;
  selectedId.value = created.check_id;
  filter.value = "all";
  showFlash(
    t("quality.flash.created", {
      id: created.check_id,
      state: stateLabel(created.state),
    }),
  );
  if (created.state !== "pending") quality.startPolling();
}
</script>

<template>
  <div class="quality-panel">
    <header class="quality-header">
      <div>
        <span class="section-eyebrow">{{ t("quality.eyebrow") }}</span>
        <h2 class="quality-title">
          {{ selectedTask?.target_skill ?? t("quality.title") }}
          <span v-if="selectedTask" class="quality-mono quality-title-id">
            {{ selectedTask.check_id }}
          </span>
        </h2>
        <p v-if="selectedTask" class="quality-meta">
          <span>{{ selectedTask.ability }}</span>
          <span>·</span>
          <span>{{ t("quality.meta.createdAt") }} {{ formatTime(selectedTask.created_at) }}</span>
          <span>·</span>
          <span>{{ t("quality.attempts", { count: selectedTask.attempts }) }}</span>
          <span>·</span>
          <span class="quality-mono">{{ t("quality.reproducible") }}</span>
        </p>
        <p v-else class="quality-meta">
          <span>{{ projectName }}</span>
        </p>
      </div>
      <div class="quality-header-actions">
        <span class="quality-project"> {{ t("quality.project.label") }}: {{ projectName }} </span>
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
    <p v-else-if="quality.error.value" class="quality-notice is-error">
      {{ quality.error.value }}
    </p>
    <p v-if="flash" class="quality-flash">{{ flash }}</p>

    <div class="quality-body">
      <aside class="quality-list">
        <div class="quality-list-head">
          <div class="quality-list-title">
            <span>{{ t("quality.list.title") }}</span>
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
        <ul class="quality-rows">
          <li v-for="task in filteredTasks" :key="task.check_id">
            <button
              type="button"
              :class="['quality-row', { 'is-on': task.check_id === selectedId }]"
              @click="selectTask(task.check_id)"
            >
              <span class="quality-row-top">
                <span :class="['quality-dot', `is-${task.state}`]"></span>
                <span class="quality-row-skill">{{ task.target_skill }}</span>
                <span class="quality-row-time">{{ formatTime(task.created_at).slice(11) }}</span>
              </span>
              <span class="quality-row-meta">
                <span>{{ task.check_id }}</span>
                <span>{{ verdictLabel(task.verdict) || stateLabel(task.state) }}</span>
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
          <div class="quality-detail-actions">
            <UiButton variant="secondary" size="sm" @click="selectTask(selectedTask.check_id)">
              {{ t("quality.refreshOne") }}
            </UiButton>
            <UiButton
              variant="primary"
              size="sm"
              :disabled="!canStart || busyAction !== ''"
              @click="startSelected"
            >
              {{ busyAction === "start" ? t("quality.starting") : t("quality.start") }}
            </UiButton>
            <UiButton
              v-if="canRetry || busyAction === 'retry'"
              variant="secondary"
              size="sm"
              :disabled="busyAction !== ''"
              @click="retrySelected"
            >
              {{ busyAction === "retry" ? t("quality.retrying") : t("quality.retry") }}
            </UiButton>
            <UiButton
              v-if="canCancel"
              variant="secondary"
              size="sm"
              :disabled="busyAction !== ''"
              @click="cancelSelected"
            >
              {{ t("quality.cancel") }}
            </UiButton>
          </div>

          <div v-if="selectedStatus?.error" class="quality-error">
            <span class="quality-mono">{{ selectedStatus.error.code }}</span>
            <span>{{ selectedStatus.error.detail }}</span>
          </div>

          <QualityStageStepper :task="selectedTask" :status="selectedStatus" />

          <dl class="quality-kv">
            <div>
              <dt>{{ t("quality.kv.created") }}</dt>
              <dd>{{ formatTime(selectedTask.created_at) }}</dd>
            </div>
            <div>
              <dt>{{ t("quality.kv.started") }}</dt>
              <dd>{{ formatTime(selectedStatus?.started_at) }}</dd>
            </div>
            <div>
              <dt>{{ t("quality.kv.finished") }}</dt>
              <dd>{{ formatTime(selectedStatus?.finished_at ?? selectedTask.finished_at) }}</dd>
            </div>
            <div>
              <dt>{{ t("quality.kv.model") }}</dt>
              <dd class="quality-mono">{{ engineInfo?.model || "—" }}</dd>
            </div>
            <div>
              <dt>{{ t("quality.kv.turns") }} / {{ t("quality.kv.toolCalls") }}</dt>
              <dd>{{ engineInfo ? `${engineInfo.turns} / ${engineInfo.tool_calls}` : "—" }}</dd>
            </div>
            <div>
              <dt>{{ t("quality.kv.tokens") }}</dt>
              <dd class="quality-mono">
                {{
                  engineInfo
                    ? `${engineInfo.input_tokens} in / ${engineInfo.output_tokens} out`
                    : "—"
                }}
              </dd>
            </div>
          </dl>

          <section class="quality-report-area">
            <template v-if="selectedReport">
              <QualityReport :report="selectedReport" />
            </template>
            <p v-else-if="selectedTask.state === 'done'" class="quality-muted">
              {{ t("quality.report.loading") }}
            </p>
            <p v-else class="quality-note">
              {{
                selectedTask.state === "pending"
                  ? t("quality.createNotRun")
                  : selectedTask.state === "failed"
                    ? t("quality.report.failedHint")
                    : t("quality.report.pending")
              }}
            </p>
          </section>
        </template>
      </section>
    </div>

    <QualityCreateDialog
      v-if="dialogOpen"
      :endpoints="endpoints"
      :skills="skills"
      :loading="optionsLoading"
      :submitting="submitting"
      :submit-error="quality.error.value"
      @close="dialogOpen = false"
      @submit="submitCreate"
    />
  </div>
</template>

<style scoped>
.quality-panel {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
  overflow: hidden;
  color: var(--color-text);
}

.quality-header {
  display: flex;
  flex: 0 0 auto;
  gap: var(--spacing-4);
  align-items: flex-start;
  justify-content: space-between;
  padding: var(--spacing-4) var(--spacing-4) var(--spacing-3);
  border-bottom: 1px solid var(--color-border);
}

.quality-title {
  margin: 0.25rem 0 0;
  font-size: 1.0625rem;
  font-weight: 600;
}

.quality-title-id {
  color: var(--color-text-subtle);
  font-weight: 400;
}

.quality-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 0.5rem;
  align-items: center;
  margin: 0.375rem 0 0;
  color: var(--color-text-subtle);
  font-size: var(--font-ui-eyebrow);
}

.quality-header-actions {
  display: flex;
  gap: var(--spacing-2);
  align-items: center;
}

.quality-project {
  padding: 0 0.5rem;
  border: 1px solid var(--color-border);
  border-radius: 999px;
  color: var(--color-text-muted);
  font-size: var(--font-ui-eyebrow);
}

.quality-notice {
  margin: 0;
  padding: 0.5rem var(--spacing-4);
  border-bottom: 1px solid var(--color-border);
  background: var(--color-surface-2);
  color: var(--color-text-muted);
  font-size: var(--font-ui-note);
}

.quality-notice.is-error {
  color: var(--color-danger);
}

.quality-flash {
  margin: 0;
  padding: 0.375rem var(--spacing-4);
  border-bottom: 1px solid var(--color-border);
  color: var(--color-success);
  font-size: var(--font-ui-note);
}

.quality-body {
  display: grid;
  grid-template-columns: 18rem minmax(0, 1fr);
  flex: 1;
  min-height: 0;
}

.quality-list {
  display: flex;
  flex-direction: column;
  min-height: 0;
  border-right: 1px solid var(--color-border);
}

.quality-list-head {
  display: flex;
  flex: 0 0 auto;
  flex-direction: column;
  gap: var(--spacing-2);
  padding: var(--spacing-3);
  border-bottom: 1px solid var(--color-border);
}

.quality-list-title {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  color: var(--color-text-muted);
  font-size: var(--font-ui-note);
}

.quality-filters {
  display: flex;
  flex-wrap: wrap;
  gap: 0.25rem;
}

.quality-filter {
  padding: 0.0625rem 0.4375rem;
  border: 1px solid var(--color-border);
  border-radius: 999px;
  background: transparent;
  color: var(--color-text-subtle);
  font-size: var(--font-ui-eyebrow);
  cursor: pointer;
}

.quality-filter.is-on {
  border-color: var(--color-border-strong);
  background: var(--color-surface-2);
  color: var(--color-text);
}

.quality-rows {
  flex: 1;
  min-height: 0;
  margin: 0;
  padding: 0.375rem;
  overflow-y: auto;
  list-style: none;
}

.quality-row {
  display: flex;
  flex-direction: column;
  gap: 0.1875rem;
  width: 100%;
  margin-bottom: 0.25rem;
  padding: 0.5rem 0.625rem;
  border: 1px solid transparent;
  border-radius: var(--radius-md);
  background: transparent;
  color: var(--color-text-muted);
  text-align: left;
  cursor: pointer;
}

.quality-row:hover {
  background: var(--color-surface);
}

.quality-row.is-on {
  border-color: var(--color-border-strong);
  background: var(--color-selected);
}

.quality-row-top {
  display: flex;
  gap: 0.5rem;
  align-items: center;
}

.quality-dot {
  width: 0.375rem;
  height: 0.375rem;
  border-radius: 50%;
  background: var(--color-text-subtle);
}

.quality-dot.is-done {
  background: var(--color-success);
}

.quality-dot.is-failed {
  background: var(--color-danger);
}

.quality-dot.is-running,
.quality-dot.is-queued {
  background: var(--color-warn);
}

.quality-dot.is-cancelled {
  background: var(--color-text-muted);
}

.quality-row-skill {
  overflow: hidden;
  color: var(--color-text);
  font-size: var(--font-ui-note);
  font-weight: 600;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.quality-row-time {
  margin-left: auto;
  color: var(--color-text-subtle);
  font-size: var(--font-ui-eyebrow);
}

.quality-row-meta {
  display: flex;
  gap: 0.5rem;
  align-items: center;
  color: var(--color-text-subtle);
  font-family: var(--font-ui-code);
  font-size: var(--font-ui-eyebrow);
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

.quality-detail-actions {
  display: flex;
  gap: var(--spacing-2);
  justify-content: flex-end;
  margin-bottom: var(--spacing-2);
}

.quality-error {
  display: flex;
  gap: var(--spacing-2);
  margin-bottom: var(--spacing-3);
  padding: var(--spacing-2) var(--spacing-3);
  border: 1px solid var(--color-danger);
  border-radius: var(--radius-md);
  color: var(--color-danger);
  font-size: var(--font-ui-note);
}

.quality-kv {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 0.625rem var(--spacing-4);
  margin: var(--spacing-3) 0 var(--spacing-4);
  padding-bottom: var(--spacing-3);
  border-bottom: 1px solid var(--color-border);
}

.quality-kv div {
  display: flex;
  flex-direction: column;
  gap: 0.125rem;
}

.quality-kv dt {
  color: var(--color-text-subtle);
  font-size: var(--font-ui-eyebrow);
  letter-spacing: 0.04em;
  text-transform: uppercase;
}

.quality-kv dd {
  margin: 0;
  color: var(--color-text-muted);
  font-size: var(--font-ui-note);
}

.quality-report-area {
  padding-bottom: var(--spacing-4);
}

.quality-mono {
  font-family: var(--font-ui-code);
  font-size: var(--font-ui-eyebrow);
}

.quality-muted {
  margin: var(--spacing-2) 0;
  color: var(--color-text-subtle);
  font-size: var(--font-ui-note);
}

.quality-note {
  margin: 0;
  color: var(--color-text-subtle);
  font-size: var(--font-ui-eyebrow);
}
</style>
