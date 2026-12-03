<!--
SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>

SPDX-License-Identifier: Apache-2.0
-->

<script setup lang="ts">
import { useConnectionStore } from "@ghrah/observer-core";
import { computed, onMounted, onUnmounted, reactive, ref, watch } from "vue";
import { useI18n } from "vue-i18n";

const props = withDefaults(defineProps<{ embedded?: boolean }>(), { embedded: false });
const emit = defineEmits<{ close: [] }>();

type TaskStatus =
  | "created"
  | "queued"
  | "ingesting"
  | "analyzing"
  | "running"
  | "aggregating"
  | "evaluating"
  | "rejected"
  | "failed"
  | "done";

type TaskTab = "overview" | "goal" | "participation" | "subtasks" | "evaluation" | "artifacts";

type TaskFilter = "all" | "running" | "rejected" | "done";
type ToastKind = "" | "ok" | "err";

interface AbilityInfo {
  full_name?: string;
  version?: string;
  digest?: string;
}

interface GoalReport {
  total?: number;
  included?: number;
  excluded?: number;
  needs_review?: number;
  excluded_ratio?: number;
  status?: string;
  error_code?: string | null;
}

interface GoalRecord {
  traj_id: string;
  filter_status?: string;
  relevant?: boolean;
  task_type?: string;
  main_goal?: string;
}

interface ParticipationMember {
  key: string;
  type: string;
  participating_trajectories?: number;
  evidence?: { loaded?: number; called?: number; failed?: number };
  confidence?: string;
  evolvable?: boolean;
  status: string;
}

interface Participation {
  summary?: { participating?: number; evolvable?: number; skipped?: number };
  members?: ParticipationMember[];
}

interface Subtask {
  member_key: string;
  member_type: string;
  status: string;
  attempts?: number;
  last_error?: string | null;
}

interface VerificationCheck {
  id: string;
  ok: boolean;
  detail: string;
}

interface Evaluation {
  candidate?: string;
  baseline?: string;
  decision?: string;
  verification?: {
    ok?: boolean;
    checks?: VerificationCheck[];
    violations?: string[];
  };
}

interface RunError {
  at?: string;
  error?: string;
  message?: string;
}

interface TaskReportProblem {
  member_key?: string;
  kind?: string;
  title?: string;
  confidence?: string;
}

interface TaskReportChange {
  member_key?: string;
  files?: number;
  proposed?: number;
  applied?: number;
  rejected?: number;
}

interface TaskReport {
  status?: string;
  mode?: string;
  decision?: string;
  summary?: {
    trajectories?: number;
    included?: number;
    excluded?: number;
    needs_review?: number;
    participating?: number;
    evolvable?: number;
    records?: number;
    changes?: number;
    verification_ok?: boolean;
  };
  problems?: TaskReportProblem[];
  changes?: TaskReportChange[];
  verification?: {
    ok?: boolean;
    checks?: VerificationCheck[];
    violations?: string[];
  };
  version?: {
    base_version?: string;
    candidate_version?: string;
    candidate_digest?: string;
    adopted?: boolean;
    installed_version?: string;
    installed_root?: string;
  };
  notices?: string[];
}

interface EvolutionLog {
  t: string;
  cls?: string;
  text: string;
}

interface EvolutionTask {
  task_id: string;
  status: TaskStatus;
  error_code?: string | null;
  ability?: AbilityInfo;
  created_at?: string | null;
  started_at?: string | null;
  pool?: { count?: number; sha256?: string };
  outcome_count?: number;
  goal_report?: GoalReport | null;
  goal_records?: GoalRecord[];
  participation?: Participation | null;
  subtasks?: Subtask[];
  run_result?: Record<string, unknown> | null;
  report?: TaskReport | null;
  run_error?: RunError | null;
  adoption?: { version?: string } | null;
  decision?: string | null;
  candidate?: boolean;
  candidate_files?: string[];
  evaluation?: Evaluation | null;
  artifacts?: string[];
  logs?: EvolutionLog[];
  live?: boolean;
}

type RawEvolutionTask = Omit<EvolutionTask, "artifacts"> & {
  artifacts?: Array<string | { path: string }>;
};

interface TrajectoryItem {
  session_id: string;
  project_id: string;
  project_name: string;
  branch_id: string;
  title: string;
  node_count: number;
  updated_at: string;
  ability_names: string[];
}

interface AbilityCatalogItem {
  full_name: string;
  version: string;
  title?: string;
  member_count?: number;
  skill_count?: number;
}

interface ModelEndpoint {
  name: string;
  model_name: string;
  api_format?: string;
}

interface Toast {
  id: number;
  message: string;
  kind: ToastKind;
}

const connection = useConnectionStore();
const { t, locale } = useI18n();

const tasks = ref<EvolutionTask[]>([]);
const selectedId = ref<string | null>(null);
const filter = ref<TaskFilter>("all");
const search = ref("");
const tab = ref<TaskTab>("overview");
const live = ref(false);
const loadingTasks = ref(false);
const taskModalOpen = ref(false);
const submitting = ref(false);
const formError = ref("");
const modelEndpoint = ref("");
const customModel = ref("");
const runMode = ref<"full" | "ingest">("full");
const taskId = ref("");
const toasts = ref<Toast[]>([]);
const apiError = ref("");
const catalogLoading = ref(false);
const catalogError = ref("");
const catalogSearch = ref("");
const selectedSessions = ref<Set<string>>(new Set());
const selectedAbility = ref<string | null>(null);
const artifactPreview = reactive({
  open: false,
  path: "",
  content: "",
  loading: false,
  error: "",
});

const catalog = reactive<{
  trajectories: TrajectoryItem[];
  abilities: AbilityCatalogItem[];
  models: ModelEndpoint[];
}>({
  trajectories: [],
  abilities: [],
  models: [],
});

let toastSeq = 0;
let pollTimer: ReturnType<typeof setInterval> | undefined;
let eventSource: EventSource | undefined;
let styleLink: HTMLLinkElement | undefined;

const debugApiBase = new URLSearchParams(window.location.search).get("api")?.trim() ?? "";
const apiBase = computed(() => (debugApiBase || connection.httpBaseUrl || "").replace(/\/$/, ""));
const selectedTask = computed(
  () => tasks.value.find((task) => task.task_id === selectedId.value) ?? null,
);
const selectedAbilityName = computed(() => selectedAbility.value);
const activeStatuses = new Set<TaskStatus>([
  "queued",
  "ingesting",
  "analyzing",
  "running",
  "aggregating",
  "evaluating",
]);

const filteredTasks = computed(() => {
  const query = search.value.trim().toLowerCase();
  return tasks.value.filter((task) => {
    const statusHit =
      filter.value === "all" ||
      (filter.value === "running" && activeStatuses.has(task.status)) ||
      (filter.value === "rejected" && task.status === "rejected") ||
      (filter.value === "done" && task.status === "done");
    const text = `${task.task_id} ${task.ability?.full_name || ""}`.toLowerCase();
    return statusHit && (!query || text.includes(query));
  });
});

const filteredTrajectories = computed(() => {
  const query = catalogSearch.value.trim().toLowerCase();
  if (!query) return catalog.trajectories;
  return catalog.trajectories.filter((item) => {
    const text = [item.title, item.project_name, item.project_id, ...(item.ability_names || [])]
      .join(" ")
      .toLowerCase();
    return text.includes(query);
  });
});

const trajectoryGroups = computed(() => {
  const groups = new Map<string, TrajectoryItem[]>();
  for (const item of filteredTrajectories.value) {
    const key = item.project_id || item.project_name || "unknown";
    const list = groups.get(key) ?? [];
    list.push(item);
    groups.set(key, list);
  }
  const nameCounts = new Map<string, number>();
  for (const items of groups.values()) {
    const name = items[0]?.project_name || items[0]?.project_id || "unknown";
    nameCounts.set(name, (nameCounts.get(name) ?? 0) + 1);
  }
  return [...groups.entries()].map(([projectId, items]) => {
    const name = items[0]?.project_name || projectId;
    return {
      projectId,
      name,
      // 同名 project 很常见（例如多个“客户”），附加短 id 便于区分。
      label: (nameCounts.get(name) ?? 0) > 1 ? `${name} · ${projectId.slice(0, 8)}` : name,
      items,
    };
  });
});

function trajectoryKey(item: TrajectoryItem): string {
  return `${item.project_id}\u0000${item.session_id}`;
}

const selectedItems = computed(() =>
  catalog.trajectories.filter((item) => selectedSessions.value.has(trajectoryKey(item))),
);
const selectedProjectCount = computed(
  () => new Set(selectedItems.value.map((item) => item.project_id)).size,
);
const selectedSelections = computed(() =>
  selectedItems.value.map((item) => ({
    project_id: item.project_id,
    session_id: item.session_id,
  })),
);
const canCreate = computed(() => selectedSessions.value.size > 0 && Boolean(selectedAbility.value));
const customModelActive = computed(() => modelEndpoint.value === "__custom");

const selectedTaskRunning = computed(() => {
  const task = selectedTask.value;
  return task ? activeStatuses.has(task.status) : false;
});
const selectedTaskTerminal = computed(() => {
  const task = selectedTask.value;
  if (!task) return false;
  return (
    ["rejected", "failed", "done"].includes(task.status) ||
    Boolean(task.candidate) ||
    Boolean(task.evaluation?.decision)
  );
});

const tabs = computed(() => {
  const task = selectedTask.value;
  return [
    { id: "overview" as const, label: t("evolution.tabs.overview"), count: null },
    {
      id: "goal" as const,
      label: t("evolution.tabs.goal"),
      count: task?.goal_report?.total ?? null,
    },
    {
      id: "participation" as const,
      label: t("evolution.tabs.participation"),
      count: task?.participation?.members?.length ?? null,
    },
    {
      id: "subtasks" as const,
      label: t("evolution.tabs.subtasks"),
      count: task?.subtasks?.length ?? null,
    },
    {
      id: "evaluation" as const,
      label: t("evolution.tabs.evaluation"),
      count: task?.candidate || task?.evaluation?.decision ? 1 : null,
    },
    {
      id: "artifacts" as const,
      label: t("evolution.tabs.artifacts"),
      count: task?.artifacts?.length ?? null,
    },
  ];
});

function statusLabel(status: string): string {
  return t(`evolution.status.${status}`);
}

function statusColor(status: string): string {
  const map: Record<string, string> = {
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
  return map[status] || "created";
}

function shortTime(iso?: string | null): string {
  if (!iso) return "—";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  return new Intl.DateTimeFormat(locale.value, {
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).format(date);
}

function shortDateTime(iso?: string | null): string {
  if (!iso) return "—";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  return new Intl.DateTimeFormat(locale.value, {
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).format(date);
}

function apiUrl(path: string): string {
  return `${apiBase.value}${path}`;
}

interface FetchOptions {
  method?: string;
  body?: string;
  headers?: Record<string, string>;
}

async function api<T>(path: string, options: FetchOptions = {}): Promise<T> {
  const response = await fetch(apiUrl(path), {
    ...options,
    headers: {
      ...(options.body === undefined ? {} : { "content-type": "application/json" }),
      ...options.headers,
    },
  });
  if (!response.ok) {
    let detail = `HTTP ${response.status}`;
    try {
      const payload = (await response.json()) as { detail?: string };
      detail = payload.detail || detail;
    } catch {
      // Keep the status text when the response is not JSON.
    }
    throw new Error(detail);
  }
  return (await response.json()) as T;
}

function normaliseLiveTask(raw: RawEvolutionTask): EvolutionTask {
  const runError = raw.run_error || null;
  return {
    ...raw,
    status: raw.status || "created",
    ability: raw.ability || {},
    pool: raw.pool || { count: 0 },
    goal_report: raw.goal_report || null,
    goal_records: raw.goal_records || [],
    participation: raw.participation || null,
    subtasks: raw.subtasks || [],
    run_result: raw.run_result || null,
    report: raw.report || null,
    run_error: runError,
    adoption: raw.adoption || null,
    decision: raw.decision || null,
    candidate: Boolean(raw.candidate || raw.candidate_files?.length),
    candidate_files: raw.candidate_files || [],
    evaluation: raw.evaluation || null,
    artifacts: raw.artifacts?.length
      ? raw.artifacts.map((item) => (typeof item === "string" ? item : item.path))
      : raw.candidate
        ? ["task.json", "candidate/ability.yaml", "delta.yaml"]
        : ["task.json", "evolution.db"],
    logs: runError
      ? [
          {
            t: shortTime(runError.at),
            cls: "err",
            text: `${runError.error || "run_error"}: ${runError.message || ""}`,
          },
        ]
      : [],
    live: true,
  };
}

async function loadTasks(notify = false): Promise<void> {
  loadingTasks.value = true;
  try {
    const payload = await api<RawEvolutionTask[]>("/api/v1/evolution/tasks");
    tasks.value = payload.map(normaliseLiveTask);
    live.value = true;
    apiError.value = "";
    if (!selectedId.value || !tasks.value.some((task) => task.task_id === selectedId.value)) {
      selectedId.value = tasks.value[0]?.task_id ?? null;
    }
    if (notify) toast(t("evolution.toast.refreshed"), "ok");
  } catch (error) {
    live.value = false;
    apiError.value = error instanceof Error ? error.message : String(error);
    if (notify) toast(t("evolution.toast.apiFailed", { message: apiError.value }), "err");
  } finally {
    loadingTasks.value = false;
  }
}

async function loadCatalog(): Promise<void> {
  catalogLoading.value = true;
  catalogError.value = "";
  try {
    const [trajectories, abilities, models] = await Promise.all([
      api<TrajectoryItem[]>("/api/v1/evolution/catalog/trajectories"),
      api<AbilityCatalogItem[]>("/api/v1/evolution/catalog/abilities"),
      api<ModelEndpoint[]>("/api/v1/evolution/models"),
    ]);
    catalog.trajectories = trajectories;
    catalog.abilities = abilities;
    catalog.models = models;
    if (!modelEndpoint.value) {
      modelEndpoint.value = models[0]?.name || "glm-5.3";
    }
  } catch (error) {
    catalogError.value = error instanceof Error ? error.message : String(error);
  } finally {
    catalogLoading.value = false;
  }
}

function openTaskModal(): void {
  taskModalOpen.value = true;
  formError.value = "";
  selectedSessions.value = new Set();
  selectedAbility.value = null;
  if (!catalog.trajectories.length && !catalog.abilities.length) {
    void loadCatalog();
  }
}

function closeTaskModal(): void {
  taskModalOpen.value = false;
}

function toggleSession(item: TrajectoryItem): void {
  const key = trajectoryKey(item);
  const next = new Set(selectedSessions.value);
  if (next.has(key)) next.delete(key);
  else next.add(key);
  selectedSessions.value = next;
}

function selectAbility(fullName: string): void {
  selectedAbility.value = fullName;
}

function selectVisible(): void {
  selectedSessions.value = new Set(filteredTrajectories.value.map((item) => trajectoryKey(item)));
}

async function createTask(startAfter = false): Promise<void> {
  formError.value = "";
  if (!canCreate.value) {
    formError.value = t("evolution.modal.createError");
    return;
  }
  submitting.value = true;
  const endpoint =
    modelEndpoint.value === "__custom" ? customModel.value.trim() : modelEndpoint.value;
  try {
    const created = await api<RawEvolutionTask>("/api/v1/evolution/tasks", {
      method: "POST",
      body: JSON.stringify({
        selections: selectedSelections.value,
        ability_full_name: selectedAbility.value,
        model_endpoint: endpoint || null,
        task_id: taskId.value.trim() || null,
        mode: runMode.value,
      }),
    });
    closeTaskModal();
    await loadTasks();
    selectedId.value = created.task_id;
    if (startAfter) {
      try {
        await api(`/api/v1/evolution/tasks/${encodeURIComponent(created.task_id)}/start`, {
          method: "POST",
        });
        startEvents(created.task_id);
        toast(t("evolution.toast.createdAndStarted", { id: created.task_id }), "ok");
      } catch (error) {
        toast(t("evolution.toast.startFailed", { message: String(error) }), "err");
      }
    } else {
      toast(t("evolution.toast.created", { id: created.task_id }), "ok");
    }
  } catch (error) {
    formError.value = error instanceof Error ? error.message : String(error);
  } finally {
    submitting.value = false;
  }
}

async function retryTask(): Promise<void> {
  if (!selectedTask.value) return;
  if (!window.confirm(t("evolution.inspector.retryConfirm", { id: selectedTask.value.task_id }))) {
    return;
  }
  try {
    const result = await api<{ job?: string; status?: string }>(
      `/api/v1/evolution/tasks/${encodeURIComponent(selectedTask.value.task_id)}/retry`,
      { method: "POST" },
    );
    if (result.job === "not_pending") {
      toast(t("evolution.toast.retryFailed", { message: result.status || result.job }), "err");
      return;
    }
    toast(t("evolution.toast.retried"), "ok");
    await loadTasks();
    await refreshSelected();
    startEvents(selectedTask.value.task_id);
  } catch (error) {
    toast(t("evolution.toast.retryFailed", { message: String(error) }), "err");
  }
}

async function refreshSelected(): Promise<void> {
  if (!selectedTask.value) return;
  try {
    const detail = await api<RawEvolutionTask>(
      `/api/v1/evolution/tasks/${encodeURIComponent(selectedTask.value.task_id)}`,
    );
    Object.assign(selectedTask.value, normaliseLiveTask(detail));
    toast(t("evolution.toast.refreshed"), "ok");
  } catch (error) {
    toast(t("evolution.toast.refreshFailed", { message: String(error) }), "err");
  }
}

function selectTask(id: string): void {
  selectedId.value = id;
  tab.value = "overview";
  const task = tasks.value.find((item) => item.task_id === id);
  if (task && activeStatuses.has(task.status)) startEvents(id);
}

async function startTask(): Promise<void> {
  if (!selectedTask.value) return;
  try {
    const result = await api<{ job?: string; status?: string }>(
      `/api/v1/evolution/tasks/${encodeURIComponent(selectedTask.value.task_id)}/start`,
      { method: "POST" },
    );
    if (result.job === "not_pending") {
      toast(t("evolution.toast.startFailed", { message: result.status || result.job }), "err");
      return;
    }
    toast(t("evolution.toast.started"), "ok");
    await loadTasks();
    await refreshSelected();
    startEvents(selectedTask.value.task_id);
  } catch (error) {
    toast(t("evolution.toast.startFailed", { message: String(error) }), "err");
  }
}

async function cancelTask(): Promise<void> {
  if (!selectedTask.value) return;
  if (!window.confirm(t("evolution.inspector.cancelConfirm", { id: selectedTask.value.task_id }))) {
    return;
  }
  try {
    await api(`/api/v1/evolution/tasks/${encodeURIComponent(selectedTask.value.task_id)}/cancel`, {
      method: "POST",
    });
    toast(t("evolution.toast.cancelRequested"), "");
    await refreshSelected();
  } catch (error) {
    toast(t("evolution.toast.cancelFailed", { message: String(error) }), "err");
  }
}

async function adoptTask(): Promise<void> {
  if (!selectedTask.value) return;
  try {
    await api(`/api/v1/evolution/tasks/${encodeURIComponent(selectedTask.value.task_id)}/adopt`, {
      method: "POST",
    });
    toast(t("evolution.toast.adopted"), "ok");
    await refreshSelected();
  } catch (error) {
    toast(t("evolution.toast.adoptFailed", { message: String(error) }), "err");
  }
}

async function rollbackTask(): Promise<void> {
  if (!selectedTask.value) return;
  try {
    await api(
      `/api/v1/evolution/tasks/${encodeURIComponent(selectedTask.value.task_id)}/rollback`,
      { method: "POST" },
    );
    toast(t("evolution.toast.rolledBack"), "ok");
    await refreshSelected();
  } catch (error) {
    toast(t("evolution.toast.rollbackFailed", { message: String(error) }), "err");
  }
}

async function copyTaskId(): Promise<void> {
  if (!selectedId.value) return;
  try {
    await navigator.clipboard.writeText(selectedId.value);
    toast(t("evolution.toast.copied"), "ok");
  } catch {
    toast(t("evolution.toast.copyFailed"), "err");
  }
}

function closeEvents(): void {
  if (eventSource) {
    eventSource.close();
    eventSource = undefined;
  }
  if (pollTimer) {
    clearInterval(pollTimer);
    pollTimer = undefined;
  }
}

function startPolling(taskIdValue: string): void {
  if (pollTimer) clearInterval(pollTimer);
  pollTimer = setInterval(async () => {
    const task = tasks.value.find((item) => item.task_id === taskIdValue);
    if (!task) return;
    try {
      const detail = await api<RawEvolutionTask>(
        `/api/v1/evolution/tasks/${encodeURIComponent(taskIdValue)}`,
      );
      Object.assign(task, normaliseLiveTask(detail));
      if (task.run_result || ["rejected", "failed", "done"].includes(task.status)) {
        closeEvents();
      }
    } catch {
      closeEvents();
    }
  }, 2000);
}

function startEvents(taskIdValue: string): void {
  closeEvents();
  if (typeof EventSource === "undefined") {
    startPolling(taskIdValue);
    return;
  }
  const source = new EventSource(
    apiUrl(`/api/v1/evolution/tasks/${encodeURIComponent(taskIdValue)}/events`),
  );
  eventSource = source;
  source.onmessage = (event) => {
    try {
      const detail = JSON.parse(event.data) as EvolutionTask;
      const task = tasks.value.find((item) => item.task_id === taskIdValue);
      if (!task) return;
      Object.assign(task, normaliseLiveTask(detail));
      if (task.run_result || ["rejected", "failed", "done"].includes(task.status)) {
        closeEvents();
      }
    } catch {
      // Ignore one malformed SSE event.
    }
  };
  source.onerror = () => {
    closeEvents();
    startPolling(taskIdValue);
  };
}

function toast(message: string, kind: ToastKind = ""): void {
  const id = ++toastSeq;
  toasts.value.push({ id, message, kind });
  window.setTimeout(() => {
    toasts.value = toasts.value.filter((item) => item.id !== id);
  }, 4200);
}

function openDetails(tabId: TaskTab): void {
  tab.value = tabId;
}

function goalRows(task: EvolutionTask): GoalRecord[] {
  if (task.goal_records?.length) {
    return task.goal_records.map((row) => ({
      ...row,
      filter_status: row.filter_status || (row.relevant ? "included" : "excluded"),
    }));
  }
  return [];
}

function stageModel(task: EvolutionTask) {
  const hasGoal = Boolean(task.goal_report);
  const hasPart = Boolean(task.participation);
  const hasSub = (task.subtasks || []).length > 0;
  const hasCandidate = Boolean(task.candidate);
  const hasEval = Boolean(task.evaluation);
  let active = 0;
  let danger = -1;
  let done = 0;
  if (task.status === "created") {
    active = 0;
    done = 0;
  } else if (task.status === "queued") {
    active = 0;
    done = 0;
  } else if (task.status === "ingesting") {
    active = 1;
    done = 0;
  } else if (task.status === "analyzing") {
    active = hasGoal ? 3 : 2;
    done = hasGoal ? 3 : 1;
  } else if (task.status === "rejected" || task.status === "failed") {
    active = hasGoal && hasPart ? 3 : hasGoal ? 2 : 1;
    danger = active;
    done = active;
  } else if (task.status === "running") {
    active = hasSub ? 4 : 3;
    done = hasSub ? 4 : 3;
  } else if (task.status === "done") {
    active = 6;
    done = 6;
  }
  if (hasEval) {
    active = 6;
    done = 5;
  } else if (hasCandidate) {
    active = 5;
    done = 4;
  }
  const stages = [
    { label: t("evolution.stages.create"), note: t("evolution.stages.snapshot") },
    { label: t("evolution.stages.ingest"), note: t("evolution.stages.trajectory") },
    { label: t("evolution.stages.goal"), note: t("evolution.stages.p0") },
    { label: t("evolution.stages.participation"), note: t("evolution.stages.t2") },
    { label: t("evolution.stages.subtasks"), note: t("evolution.stages.members") },
    { label: t("evolution.stages.candidate"), note: t("evolution.stages.candidateNote") },
    { label: t("evolution.stages.evaluation"), note: t("evolution.stages.replay") },
  ];
  return stages.map((stage, index) => {
    let cls = "";
    if (index < done) cls = "done";
    if (index === active) cls = danger === index ? "danger" : "active";
    return { ...stage, cls };
  });
}

function artifactUrl(task: EvolutionTask, file: string): string {
  const encoded = file.split("/").map(encodeURIComponent).join("/");
  return apiUrl(`/api/v1/evolution/tasks/${encodeURIComponent(task.task_id)}/artifacts/${encoded}`);
}

async function openArtifactPreview(task: EvolutionTask, file: string): Promise<void> {
  artifactPreview.open = true;
  artifactPreview.path = file;
  artifactPreview.content = "";
  artifactPreview.error = "";
  artifactPreview.loading = true;
  try {
    const response = await fetch(artifactUrl(task, file), { cache: "no-store" });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const text = await response.text();
    try {
      artifactPreview.content = JSON.stringify(JSON.parse(text), null, 2);
    } catch {
      artifactPreview.content = text;
    }
  } catch (error) {
    artifactPreview.error = error instanceof Error ? error.message : String(error);
  } finally {
    artifactPreview.loading = false;
  }
}

function closeArtifactPreview(): void {
  artifactPreview.open = false;
}

function dismissToast(id: number): void {
  toasts.value = toasts.value.filter((item) => item.id !== id);
}

function ensureStylesheet(): void {
  if (import.meta.env.MODE === "test") return;
  if (document.getElementById("evolution-workbench-style")) return;
  const link = document.createElement("link");
  link.id = "evolution-workbench-style";
  link.rel = "stylesheet";
  link.href = new URL("evolution-workbench.css", document.baseURI).toString();
  document.head.appendChild(link);
  styleLink = link;
}

watch(selectedId, (id) => {
  if (!id) {
    closeEvents();
    return;
  }
  const task = tasks.value.find((item) => item.task_id === id);
  if (!task) {
    closeEvents();
    return;
  }
  if (activeStatuses.has(task.status)) startEvents(id);
  else closeEvents();
});

onMounted(() => {
  ensureStylesheet();
  void loadTasks();
});

onUnmounted(() => {
  closeEvents();
  if (styleLink) {
    styleLink.remove();
    styleLink = undefined;
  }
});
</script>

<template>
  <div class="evolution-page" :class="{ 'is-embedded': props.embedded }">
    <div class="app">
      <header v-if="props.embedded" class="panel-head">
        <div class="panel-head-main">
          <span class="panel-eyebrow">{{ $t("evolution.eyebrow") }}</span>
          <h2 class="panel-title">
            {{ selectedTask?.task_id || $t("evolution.title") }}
          </h2>
          <p v-if="selectedTask" class="panel-meta">
            <span class="mono">{{ selectedTask.ability?.full_name || "—" }}</span>
            <span class="sep">·</span>
            <span>{{ statusLabel(selectedTask.status) }}</span>
            <span class="sep">·</span>
            <span>{{ $t("evolution.overview.pool") }} {{ selectedTask.pool?.count ?? 0 }}</span>
            <span class="sep">·</span>
            <span>{{ shortDateTime(selectedTask.created_at) }}</span>
          </p>
          <p v-else class="panel-meta">{{ apiError || $t("evolution.task.noneText") }}</p>
        </div>
        <div class="top-actions">
          <span class="conn" :class="{ live }">
            <span class="conn-dot"></span>
            <span>{{
              live ? $t("evolution.connection.live") : $t("evolution.connection.demo")
            }}</span>
          </span>
          <button class="btn" type="button" :disabled="loadingTasks" @click="loadTasks(true)">
            {{ $t("evolution.actions.refresh") }}
          </button>
          <button class="btn primary" type="button" @click="openTaskModal">
            + {{ $t("evolution.actions.newTask") }}
          </button>
        </div>
      </header>
      <header v-else class="topbar">
        <div class="brand">
          <button class="back-link" type="button" @click="emit('close')">
            ← {{ $t("evolution.back") }}
          </button>
          <div class="brand-mark">{{ $t("evolution.brandMark") }}</div>
          <div class="brand-name">{{ $t("evolution.brand") }}</div>
          <div class="brand-sub">{{ $t("evolution.brandSub") }}</div>
        </div>
        <div class="top-actions">
          <span class="conn" :class="{ live }">
            <span class="conn-dot"></span>
            <span>{{
              live ? $t("evolution.connection.live") : $t("evolution.connection.demo")
            }}</span>
          </span>
          <button class="btn" type="button" :disabled="loadingTasks" @click="loadTasks(true)">
            {{ $t("evolution.actions.refresh") }}
          </button>
          <button class="btn primary" type="button" @click="openTaskModal">
            + {{ $t("evolution.actions.newTask") }}
          </button>
        </div>
      </header>

      <div class="shell">
        <aside class="sidebar">
          <div class="sidebar-head">
            <span class="eyebrow">{{ $t("evolution.sidebar.tasks") }}</span>
            <span class="count-pill">{{ tasks.length }}</span>
          </div>
          <div class="search-wrap">
            <div class="search">
              <span>⌕</span>
              <input
                v-model="search"
                :placeholder="$t('evolution.sidebar.search')"
                autocomplete="off"
              />
            </div>
          </div>
          <div class="filters">
            <button
              v-for="item in ['all', 'running', 'rejected', 'done'] as const"
              :key="item"
              class="filter"
              :class="{ active: filter === item }"
              type="button"
              @click="filter = item"
            >
              {{ $t(`evolution.sidebar.filters.${item}`) }}
            </button>
          </div>
          <div class="task-list">
            <div v-if="!filteredTasks.length" class="empty" style="margin: 8px 4px">
              <div class="empty-icon">⌕</div>
              <div class="empty-title">{{ $t("evolution.sidebar.emptyTitle") }}</div>
              <div class="empty-text">{{ $t("evolution.sidebar.emptyText") }}</div>
            </div>
            <button
              v-for="task in filteredTasks"
              :key="task.task_id"
              class="task-item"
              :class="{ selected: task.task_id === selectedId }"
              type="button"
              @click="selectTask(task.task_id)"
            >
              <span class="status-dot" :class="statusColor(task.status)"></span>
              <span>
                <div class="id">{{ task.task_id }}</div>
                <div class="meta">
                  <span>{{ task.ability?.full_name || "—" }}</span>
                  <span class="faint">·</span>
                  <span>{{ statusLabel(task.status) }}</span>
                </div>
              </span>
              <span class="time">{{ shortTime(task.created_at) }}</span>
            </button>
          </div>
          <div class="sidebar-foot">
            <span class="runtime-chip"
              ><span class="conn-dot"></span> {{ $t("evolution.sidebar.api") }}</span
            >
            <span>{{ apiBase || $t("evolution.sidebar.local") }}</span>
          </div>
        </aside>

        <main class="workspace">
          <div v-if="!selectedTask" class="empty" style="margin-top: 16vh">
            <div class="empty-icon">◇</div>
            <div class="empty-title">{{ $t("evolution.task.noneTitle") }}</div>
            <div class="empty-text">
              {{ apiError || $t("evolution.task.noneText") }}
            </div>
          </div>
          <template v-else>
            <div class="task-head">
              <div>
                <div class="task-title-row">
                  <span class="task-title">{{ selectedTask.task_id }}</span>
                  <span class="chip" :class="statusColor(selectedTask.status)">
                    <span class="dot"></span>{{ statusLabel(selectedTask.status) }}
                  </span>
                  <span v-if="selectedTask.error_code" class="chip mono">
                    {{ selectedTask.error_code }}
                  </span>
                </div>
                <div class="task-sub">
                  <span class="mono">{{ selectedTask.ability?.full_name || "—" }}</span>
                  <span class="sep">·</span>
                  <span>v{{ selectedTask.ability?.version || "—" }}</span>
                  <span class="sep">·</span>
                  <span
                    >{{ $t("evolution.overview.pool") }} {{ selectedTask.pool?.count ?? 0 }}</span
                  >
                  <span class="sep">·</span>
                  <span>{{ shortDateTime(selectedTask.created_at) }}</span>
                </div>
              </div>
              <div class="head-actions">
                <button class="btn" type="button" @click="copyTaskId">
                  {{ $t("evolution.actions.copyId") }}
                </button>
                <button class="btn" type="button" @click="refreshSelected">
                  {{ $t("evolution.actions.refresh") }}
                </button>
              </div>
            </div>

            <div class="stage-rail">
              <div
                v-for="(stage, index) in stageModel(selectedTask)"
                :key="index"
                class="stage"
                :class="stage.cls"
              >
                <div class="stage-node">
                  {{ stage.cls === "done" ? "✓" : stage.cls === "danger" ? "!" : index + 1 }}
                </div>
                <div class="stage-label">{{ stage.label }}</div>
                <div class="stage-note">{{ stage.note }}</div>
              </div>
            </div>

            <div class="content-grid">
              <div class="main-col">
                <div class="tabs">
                  <button
                    v-for="item in tabs"
                    :key="item.id"
                    class="tab"
                    :class="{ active: tab === item.id }"
                    type="button"
                    @click="openDetails(item.id)"
                  >
                    {{ item.label }}
                    <span v-if="item.count !== null" class="num">{{ item.count }}</span>
                  </button>
                </div>
                <div class="tab-panel active">
                  <template v-if="tab === 'overview'">
                    <div class="card">
                      <div class="card-head">
                        <div>
                          <div class="card-title">{{ $t("evolution.overview.pipeline") }}</div>
                          <div class="card-sub">{{ $t("evolution.overview.pipelineSub") }}</div>
                        </div>
                        <span class="chip" :class="statusColor(selectedTask.status)">
                          <span class="dot"></span>{{ statusLabel(selectedTask.status) }}
                        </span>
                      </div>
                      <div class="card-body">
                        <div class="metrics">
                          <div class="metric">
                            <div class="k">{{ $t("evolution.overview.pool") }}</div>
                            <div class="v">{{ selectedTask.pool?.count || 0 }}</div>
                          </div>
                          <div class="metric" :class="{ good: selectedTask.goal_report?.included }">
                            <div class="k">{{ $t("evolution.overview.included") }}</div>
                            <div class="v">{{ selectedTask.goal_report?.included ?? "—" }}</div>
                          </div>
                          <div class="metric" :class="{ warn: selectedTask.goal_report?.excluded }">
                            <div class="k">{{ $t("evolution.overview.excluded") }}</div>
                            <div class="v">{{ selectedTask.goal_report?.excluded ?? "—" }}</div>
                          </div>
                          <div
                            class="metric"
                            :class="{ warn: selectedTask.goal_report?.needs_review }"
                          >
                            <div class="k">{{ $t("evolution.overview.needsReview") }}</div>
                            <div class="v">
                              {{ selectedTask.goal_report?.needs_review ?? "—" }}
                            </div>
                          </div>
                          <div
                            class="metric"
                            :class="selectedTask.participation?.summary?.evolvable ? 'good' : 'bad'"
                          >
                            <div class="k">{{ $t("evolution.overview.evolvable") }}</div>
                            <div class="v">
                              {{ selectedTask.participation?.summary?.evolvable ?? "—" }}
                            </div>
                          </div>
                        </div>

                        <div
                          v-if="
                            selectedTask.status === 'rejected' &&
                            selectedTask.error_code === 'no_evolvable_member'
                          "
                          class="callout"
                          style="margin-top: 10px"
                        >
                          <div class="co-icon">⊘</div>
                          <div>
                            <div class="co-title">
                              {{ $t("evolution.callout.noEvolvableTitle") }}
                            </div>
                            <div class="co-text">
                              {{ $t("evolution.callout.noEvolvableText") }}
                            </div>
                          </div>
                        </div>
                        <div
                          v-else-if="
                            selectedTask.status === 'rejected' &&
                            selectedTask.error_code === 'no_included'
                          "
                          class="callout warn"
                          style="margin-top: 10px"
                        >
                          <div class="co-icon">!</div>
                          <div>
                            <div class="co-title">
                              {{ $t("evolution.callout.noIncludedTitle") }}
                            </div>
                            <div class="co-text">{{ $t("evolution.callout.noIncludedText") }}</div>
                          </div>
                        </div>
                        <div
                          v-else-if="selectedTask.status === 'failed'"
                          class="callout"
                          style="margin-top: 10px"
                        >
                          <div class="co-icon">!</div>
                          <div>
                            <div class="co-title">
                              {{
                                $t("evolution.callout.failedTitle", {
                                  code: selectedTask.error_code || "run_error",
                                })
                              }}
                            </div>
                            <div class="co-text">
                              {{
                                selectedTask.logs?.[selectedTask.logs.length - 1]?.text ||
                                $t("evolution.callout.failedText")
                              }}
                            </div>
                          </div>
                        </div>

                        <div class="split" style="margin-top: 14px">
                          <div>
                            <div class="kv">
                              <span class="k">{{ $t("evolution.overview.ability") }}</span>
                              <span class="v">{{ selectedTask.ability?.full_name || "—" }}</span>
                            </div>
                            <div class="kv">
                              <span class="k">{{ $t("evolution.overview.version") }}</span>
                              <span class="v">{{ selectedTask.ability?.version || "—" }}</span>
                            </div>
                            <div class="kv">
                              <span class="k">{{ $t("evolution.overview.digest") }}</span>
                              <span class="v">
                                {{ (selectedTask.ability?.digest || "—").slice(0, 30) }}…
                              </span>
                            </div>
                          </div>
                          <div>
                            <div class="kv">
                              <span class="k">{{ $t("evolution.overview.poolHash") }}</span>
                              <span class="v">
                                {{ (selectedTask.pool?.sha256 || "—").slice(0, 22) }}…
                              </span>
                            </div>
                            <div class="kv">
                              <span class="k">{{ $t("evolution.overview.outcomes") }}</span>
                              <span class="v">{{ selectedTask.outcome_count ?? 0 }}</span>
                            </div>
                            <div class="kv">
                              <span class="k">{{ $t("evolution.overview.started") }}</span>
                              <span class="v">{{ shortTime(selectedTask.started_at) }}</span>
                            </div>
                          </div>
                        </div>
                      </div>
                    </div>

                    <div v-if="selectedTask.report" class="card">
                      <div class="card-head">
                        <div>
                          <div class="card-title">
                            {{ $t("evolution.report.title") }}
                          </div>
                          <div class="card-sub">{{ $t("evolution.report.sub") }}</div>
                        </div>
                        <span
                          class="chip"
                          :class="selectedTask.report.verification?.ok ? 'done' : 'failed'"
                        >
                          <span class="dot"></span>
                          {{
                            selectedTask.report.version?.adopted
                              ? $t("evolution.report.adopted")
                              : selectedTask.report.verification?.ok
                                ? $t("evolution.report.verified")
                                : $t("evolution.report.unverified")
                          }}
                        </span>
                      </div>
                      <div class="card-body">
                        <div class="report-grid">
                          <div class="report-section">
                            <div class="report-label">
                              {{ $t("evolution.report.problems") }}
                              <span>{{ selectedTask.report.problems?.length || 0 }}</span>
                            </div>
                            <ul v-if="selectedTask.report.problems?.length" class="report-list">
                              <li
                                v-for="(item, index) in selectedTask.report.problems"
                                :key="`problem-${index}`"
                              >
                                <b class="mono">{{ item.member_key || "—" }}</b>
                                <span>{{ item.title || "—" }}</span>
                              </li>
                            </ul>
                            <div v-else class="faint">{{ $t("evolution.report.noProblems") }}</div>
                          </div>
                          <div class="report-section">
                            <div class="report-label">
                              {{ $t("evolution.report.changes") }}
                              <span>{{ selectedTask.report.changes?.length || 0 }}</span>
                            </div>
                            <ul v-if="selectedTask.report.changes?.length" class="report-list">
                              <li
                                v-for="item in selectedTask.report.changes"
                                :key="`change-${item.member_key}`"
                              >
                                <b class="mono">{{ item.member_key || "—" }}</b>
                                <span>
                                  {{ $t("evolution.report.files", { n: item.files || 0 }) }}
                                  · {{ $t("evolution.report.applied", { n: item.applied || 0 }) }}
                                </span>
                              </li>
                            </ul>
                            <div v-else class="faint">{{ $t("evolution.report.noChanges") }}</div>
                          </div>
                        </div>

                        <div class="report-grid" style="margin-top: 10px">
                          <div class="report-section">
                            <div class="report-label">
                              {{ $t("evolution.report.verification") }}
                            </div>
                            <div class="kv">
                              <span class="k">{{ $t("evolution.report.checks") }}</span>
                              <span class="v">
                                {{ selectedTask.report.verification?.checks?.length || 0 }}
                              </span>
                            </div>
                            <div class="kv">
                              <span class="k">{{ $t("evolution.report.result") }}</span>
                              <span class="v">
                                {{
                                  selectedTask.report.verification?.ok
                                    ? $t("evolution.report.passed")
                                    : $t("evolution.report.failed")
                                }}
                              </span>
                            </div>
                            <ul
                              v-if="selectedTask.report.verification?.violations?.length"
                              class="report-list"
                            >
                              <li
                                v-for="item in selectedTask.report.verification.violations"
                                :key="item"
                              >
                                {{ item }}
                              </li>
                            </ul>
                          </div>
                          <div class="report-section">
                            <div class="report-label">{{ $t("evolution.report.version") }}</div>
                            <div class="kv">
                              <span class="k">{{ $t("evolution.report.base") }}</span>
                              <span class="v">{{
                                selectedTask.report.version?.base_version || "—"
                              }}</span>
                            </div>
                            <div class="kv">
                              <span class="k">{{ $t("evolution.report.candidate") }}</span>
                              <span class="v">
                                {{ selectedTask.report.version?.candidate_version || "—" }}
                              </span>
                            </div>
                            <div class="kv">
                              <span class="k">{{ $t("evolution.report.installed") }}</span>
                              <span class="v">
                                {{ selectedTask.report.version?.installed_version || "—" }}
                              </span>
                            </div>
                          </div>
                        </div>

                        <div v-if="selectedTask.report.notices?.length" class="report-notices">
                          <span
                            v-for="notice in selectedTask.report.notices"
                            :key="notice"
                            class="chip"
                          >
                            {{ notice }}
                          </span>
                        </div>
                      </div>
                    </div>

                    <div class="card">
                      <div class="card-head">
                        <div>
                          <div class="card-title">{{ $t("evolution.overview.runMeta") }}</div>
                          <div class="card-sub">{{ $t("evolution.overview.runMetaSub") }}</div>
                        </div>
                      </div>
                      <div class="card-body tight">
                        <div class="kv">
                          <span class="k">{{ $t("evolution.overview.taskId") }}</span>
                          <span class="v">{{ selectedTask.task_id }}</span>
                        </div>
                        <div class="kv">
                          <span class="k">{{ $t("evolution.overview.created") }}</span>
                          <span class="v">{{ shortDateTime(selectedTask.created_at) }}</span>
                        </div>
                        <div class="kv">
                          <span class="k">{{ $t("evolution.overview.errorCode") }}</span>
                          <span class="v">{{ selectedTask.error_code || "—" }}</span>
                        </div>
                        <div class="kv">
                          <span class="k">{{ $t("evolution.overview.mode") }}</span>
                          <span class="v">
                            {{
                              selectedTask.live
                                ? $t("evolution.overview.liveMode")
                                : $t("evolution.overview.demoMode")
                            }}
                          </span>
                        </div>
                      </div>
                    </div>
                  </template>

                  <template v-else-if="tab === 'goal'">
                    <div v-if="!selectedTask.goal_report" class="empty">
                      <div class="empty-icon">◌</div>
                      <div class="empty-title">{{ $t("evolution.goal.emptyTitle") }}</div>
                      <div class="empty-text">{{ $t("evolution.goal.emptyText") }}</div>
                    </div>
                    <div v-else-if="!goalRows(selectedTask).length" class="card">
                      <div class="card-head">
                        <div>
                          <div class="card-title">{{ $t("evolution.goal.summary") }}</div>
                          <div class="card-sub">{{ $t("evolution.goal.summarySub") }}</div>
                        </div>
                      </div>
                      <div class="card-body">
                        <div class="metrics" style="grid-template-columns: repeat(4, 1fr)">
                          <div class="metric">
                            <div class="k">{{ $t("evolution.goal.total") }}</div>
                            <div class="v">{{ selectedTask.goal_report.total }}</div>
                          </div>
                          <div class="metric good">
                            <div class="k">{{ $t("evolution.overview.included") }}</div>
                            <div class="v">{{ selectedTask.goal_report.included }}</div>
                          </div>
                          <div class="metric warn">
                            <div class="k">{{ $t("evolution.overview.excluded") }}</div>
                            <div class="v">{{ selectedTask.goal_report.excluded }}</div>
                          </div>
                          <div class="metric">
                            <div class="k">{{ $t("evolution.overview.needsReview") }}</div>
                            <div class="v">{{ selectedTask.goal_report.needs_review }}</div>
                          </div>
                        </div>
                        <div class="muted" style="margin-top: 12px; font-size: 11px">
                          {{ $t("evolution.goal.noRecords") }}
                        </div>
                      </div>
                    </div>
                    <div v-else class="card">
                      <div class="card-head">
                        <div>
                          <div class="card-title">{{ $t("evolution.goal.title") }}</div>
                          <div class="card-sub">
                            {{
                              $t("evolution.goal.subtitle", {
                                total: selectedTask.goal_report.total,
                                ratio: selectedTask.goal_report.excluded_ratio,
                              })
                            }}
                          </div>
                        </div>
                        <span class="chip mono">{{ $t("evolution.goal.promptVersion") }}</span>
                      </div>
                      <div class="card-body" style="padding: 0 8px 4px">
                        <table class="grid">
                          <thead>
                            <tr>
                              <th>{{ $t("evolution.goal.trajectory") }}</th>
                              <th>{{ $t("evolution.goal.result") }}</th>
                              <th>{{ $t("evolution.goal.taskType") }}</th>
                              <th>{{ $t("evolution.goal.mainGoal") }}</th>
                            </tr>
                          </thead>
                          <tbody>
                            <tr v-for="row in goalRows(selectedTask)" :key="row.traj_id">
                              <td class="mono-sm">{{ row.traj_id }}</td>
                              <td>
                                <span
                                  class="badge"
                                  :class="
                                    row.filter_status === 'included'
                                      ? 'green'
                                      : row.filter_status === 'excluded'
                                        ? 'red'
                                        : 'amber'
                                  "
                                >
                                  {{ row.filter_status }}
                                </span>
                              </td>
                              <td class="mono-sm">{{ row.task_type || "—" }}</td>
                              <td class="goal-cell">{{ row.main_goal || "—" }}</td>
                            </tr>
                          </tbody>
                        </table>
                      </div>
                    </div>
                  </template>

                  <template v-else-if="tab === 'participation'">
                    <div v-if="!selectedTask.participation" class="empty">
                      <div class="empty-icon">◌</div>
                      <div class="empty-title">{{ $t("evolution.participation.emptyTitle") }}</div>
                      <div class="empty-text">{{ $t("evolution.participation.emptyText") }}</div>
                    </div>
                    <div v-else class="card">
                      <div class="card-head">
                        <div>
                          <div class="card-title">{{ $t("evolution.participation.title") }}</div>
                          <div class="card-sub">{{ $t("evolution.participation.sub") }}</div>
                        </div>
                      </div>
                      <div class="card-body">
                        <div class="metrics" style="grid-template-columns: repeat(3, 1fr)">
                          <div class="metric">
                            <div class="k">{{ $t("evolution.participation.participating") }}</div>
                            <div class="v">
                              {{ selectedTask.participation.summary?.participating ?? "—" }}
                            </div>
                          </div>
                          <div
                            class="metric"
                            :class="{
                              good: selectedTask.participation.summary?.evolvable,
                              bad: !selectedTask.participation.summary?.evolvable,
                            }"
                          >
                            <div class="k">{{ $t("evolution.participation.evolvable") }}</div>
                            <div class="v">
                              {{ selectedTask.participation.summary?.evolvable ?? "—" }}
                            </div>
                          </div>
                          <div class="metric">
                            <div class="k">{{ $t("evolution.participation.skipped") }}</div>
                            <div class="v">
                              {{ selectedTask.participation.summary?.skipped ?? "—" }}
                            </div>
                          </div>
                        </div>
                      </div>
                      <div class="card-body" style="padding: 0 8px 4px">
                        <table class="grid">
                          <thead>
                            <tr>
                              <th>{{ $t("evolution.participation.member") }}</th>
                              <th>{{ $t("evolution.participation.type") }}</th>
                              <th>{{ $t("evolution.participation.participation") }}</th>
                              <th>{{ $t("evolution.participation.evidence") }}</th>
                              <th>{{ $t("evolution.participation.confidence") }}</th>
                              <th>{{ $t("evolution.participation.status") }}</th>
                            </tr>
                          </thead>
                          <tbody>
                            <tr
                              v-for="member in selectedTask.participation.members || []"
                              :key="member.key"
                            >
                              <td class="mono-sm">{{ member.key }}</td>
                              <td>
                                <span
                                  class="badge"
                                  :class="member.type === 'skill' ? 'purple' : 'muted'"
                                >
                                  {{ member.type }}
                                </span>
                              </td>
                              <td class="mono-sm">{{ member.participating_trajectories ?? 0 }}</td>
                              <td class="mono-sm">
                                {{
                                  $t("evolution.participation.calledLoaded", {
                                    called: member.evidence?.called ?? 0,
                                    loaded: member.evidence?.loaded ?? 0,
                                  })
                                }}
                              </td>
                              <td>
                                <span
                                  class="badge"
                                  :class="
                                    member.confidence === 'high'
                                      ? 'green'
                                      : member.confidence === 'medium'
                                        ? 'amber'
                                        : 'muted'
                                  "
                                >
                                  {{ member.confidence }}
                                </span>
                              </td>
                              <td>
                                <span class="badge" :class="member.evolvable ? 'green' : 'muted'">
                                  {{ member.status }}
                                </span>
                              </td>
                            </tr>
                          </tbody>
                        </table>
                      </div>
                    </div>
                  </template>

                  <template v-else-if="tab === 'subtasks'">
                    <div v-if="!selectedTask.subtasks?.length" class="empty">
                      <div class="empty-icon">◇</div>
                      <div class="empty-title">{{ $t("evolution.subtasks.emptyTitle") }}</div>
                      <div class="empty-text">{{ $t("evolution.subtasks.emptyText") }}</div>
                    </div>
                    <div v-else class="card">
                      <div class="card-head">
                        <div>
                          <div class="card-title">{{ $t("evolution.subtasks.title") }}</div>
                          <div class="card-sub">
                            {{
                              $t("evolution.subtasks.sub", {
                                total: selectedTask.subtasks.length,
                              })
                            }}
                          </div>
                        </div>
                      </div>
                      <div class="card-body" style="padding: 0 8px 4px">
                        <table class="grid">
                          <thead>
                            <tr>
                              <th>{{ $t("evolution.subtasks.member") }}</th>
                              <th>{{ $t("evolution.subtasks.type") }}</th>
                              <th>{{ $t("evolution.subtasks.status") }}</th>
                              <th>{{ $t("evolution.subtasks.attempts") }}</th>
                              <th>{{ $t("evolution.subtasks.lastError") }}</th>
                            </tr>
                          </thead>
                          <tbody>
                            <tr v-for="item in selectedTask.subtasks" :key="item.member_key">
                              <td class="mono-sm">{{ item.member_key }}</td>
                              <td>
                                <span class="badge muted">{{ item.member_type }}</span>
                              </td>
                              <td>
                                <span
                                  class="badge"
                                  :class="
                                    item.status === 'succeeded'
                                      ? 'green'
                                      : item.status === 'failed'
                                        ? 'red'
                                        : 'amber'
                                  "
                                >
                                  {{ item.status }}
                                </span>
                              </td>
                              <td class="mono-sm">{{ item.attempts ?? 0 }}</td>
                              <td class="goal-cell">{{ item.last_error || "—" }}</td>
                            </tr>
                          </tbody>
                        </table>
                      </div>
                    </div>
                  </template>

                  <template v-else-if="tab === 'evaluation'">
                    <div
                      v-if="
                        !selectedTask.candidate &&
                        !selectedTask.evaluation?.decision &&
                        !selectedTask.adoption
                      "
                      class="empty"
                    >
                      <div class="empty-icon">◇</div>
                      <div class="empty-title">{{ $t("evolution.evaluation.emptyTitle") }}</div>
                      <div class="empty-text">{{ $t("evolution.evaluation.emptyText") }}</div>
                    </div>
                    <template v-else>
                      <div class="card">
                        <div class="card-head">
                          <div>
                            <div class="card-title">{{ $t("evolution.evaluation.title") }}</div>
                            <div class="card-sub">
                              {{
                                selectedTask.evaluation?.candidate ||
                                selectedTask.candidate_files?.length ||
                                $t("evolution.evaluation.candidateFallback")
                              }}
                            </div>
                          </div>
                          <span
                            v-if="selectedTask.evaluation?.decision"
                            class="badge"
                            :class="
                              selectedTask.evaluation.decision === 'adopt'
                                ? 'green'
                                : selectedTask.evaluation.decision === 'reject'
                                  ? 'red'
                                  : 'amber'
                            "
                          >
                            {{ selectedTask.evaluation.decision }}
                          </span>
                        </div>
                        <div class="card-body">
                          <div class="split">
                            <div>
                              <div class="kv">
                                <span class="k">{{ $t("evolution.evaluation.base") }}</span>
                                <span class="v">
                                  {{
                                    selectedTask.evaluation?.baseline ||
                                    selectedTask.ability?.version ||
                                    "—"
                                  }}
                                </span>
                              </div>
                              <div class="kv">
                                <span class="k">{{ $t("evolution.evaluation.candidate") }}</span>
                                <span class="v">
                                  {{ selectedTask.evaluation?.candidate || "—" }}
                                </span>
                              </div>
                              <div class="kv">
                                <span class="k">{{ $t("evolution.evaluation.t1") }}</span>
                                <span class="v">
                                  {{
                                    selectedTask.evaluation?.verification?.ok
                                      ? $t("evolution.evaluation.passed")
                                      : $t("evolution.evaluation.failed")
                                  }}
                                </span>
                              </div>
                            </div>
                            <div>
                              <div class="kv">
                                <span class="k">{{ $t("evolution.evaluation.decision") }}</span>
                                <span class="v">
                                  {{ selectedTask.evaluation?.decision || "—" }}
                                </span>
                              </div>
                              <div class="kv">
                                <span class="k">{{ $t("evolution.evaluation.adopted") }}</span>
                                <span class="v">
                                  {{
                                    selectedTask.adoption
                                      ? selectedTask.adoption.version || "yes"
                                      : "—"
                                  }}
                                </span>
                              </div>
                              <div class="kv">
                                <span class="k">{{ $t("evolution.evaluation.files") }}</span>
                                <span class="v">{{
                                  selectedTask.candidate_files?.length || 0
                                }}</span>
                              </div>
                            </div>
                          </div>
                          <div
                            v-if="selectedTask.evaluation?.verification?.checks?.length"
                            style="margin-top: 12px"
                          >
                            <div
                              v-for="check in selectedTask.evaluation.verification.checks"
                              :key="check.id"
                              class="kv"
                            >
                              <span class="k">{{ check.id }}</span>
                              <span class="v">{{ check.ok ? "✓" : "✗" }} {{ check.detail }}</span>
                            </div>
                          </div>
                          <div
                            v-if="selectedTask.evaluation?.verification?.violations?.length"
                            class="callout"
                            style="margin-top: 10px"
                          >
                            <div class="co-icon">!</div>
                            <div>
                              <div class="co-title">
                                {{ $t("evolution.evaluation.t1Failed") }}
                              </div>
                              <div class="co-text">
                                {{ selectedTask.evaluation.verification.violations.join("；") }}
                              </div>
                            </div>
                          </div>
                        </div>
                      </div>
                      <div class="card">
                        <div class="card-head">
                          <div>
                            <div class="card-title">
                              {{ $t("evolution.evaluation.adoptTitle") }}
                            </div>
                            <div class="card-sub">{{ $t("evolution.evaluation.adoptSub") }}</div>
                          </div>
                        </div>
                        <div
                          class="card-body tight"
                          style="display: flex; gap: 8px; flex-wrap: wrap"
                        >
                          <button
                            class="btn primary"
                            type="button"
                            :disabled="
                              selectedTask.evaluation?.decision !== 'adopt' ||
                              Boolean(selectedTask.adoption)
                            "
                            @click="adoptTask"
                          >
                            {{ $t("evolution.actions.adopt") }}
                          </button>
                          <button
                            class="btn danger"
                            type="button"
                            :disabled="!selectedTask.adoption"
                            @click="rollbackTask"
                          >
                            {{ $t("evolution.actions.rollback") }}
                          </button>
                          <span class="faint" style="font-size: 10px; align-self: center">
                            {{
                              selectedTask.adoption
                                ? $t("evolution.evaluation.adoptedPrefix", {
                                    version: selectedTask.adoption.version || "",
                                  })
                                : $t("evolution.evaluation.notAdopted")
                            }}
                          </span>
                        </div>
                      </div>
                    </template>
                  </template>

                  <template v-else-if="tab === 'artifacts'">
                    <div class="card">
                      <div class="card-head">
                        <div>
                          <div class="card-title">{{ $t("evolution.artifacts.title") }}</div>
                          <div class="card-sub">{{ $t("evolution.artifacts.sub") }}</div>
                        </div>
                        <span class="chip mono">
                          {{
                            $t("evolution.artifacts.files", {
                              total: selectedTask.artifacts?.length || 0,
                            })
                          }}
                        </span>
                      </div>
                      <div class="card-body tight">
                        <div class="artifact-list">
                          <div
                            v-for="file in selectedTask.artifacts || []"
                            :key="file"
                            class="artifact"
                          >
                            <button
                              class="file artifact-open"
                              type="button"
                              @click="openArtifactPreview(selectedTask, file)"
                            >
                              <span class="artifact-icon" aria-hidden="true">▤</span>
                              <span class="artifact-path">{{ file }}</span>
                            </button>
                            <span class="size">{{ $t("evolution.artifacts.readOnly") }}</span>
                          </div>
                        </div>
                      </div>
                    </div>
                  </template>
                </div>
              </div>

              <aside class="inspector">
                <div class="run-card">
                  <div class="run-label">{{ $t("evolution.inspector.runControl") }}</div>
                  <div class="run-model">
                    {{
                      selectedTask.live
                        ? $t("evolution.inspector.live")
                        : $t("evolution.inspector.demo")
                    }}
                  </div>
                  <div class="run-state" :class="{ running: selectedTaskRunning }">
                    <span class="pulse"></span>
                    <span>
                      {{
                        selectedTaskRunning
                          ? $t("evolution.inspector.running")
                          : selectedTask.status === "rejected"
                            ? $t("evolution.inspector.rejected")
                            : selectedTask.status === "failed"
                              ? $t("evolution.inspector.failed")
                              : $t("evolution.inspector.waiting")
                      }}
                    </span>
                  </div>
                  <div class="run-actions">
                    <button
                      class="btn primary"
                      type="button"
                      :disabled="
                        (selectedTaskTerminal && selectedTask.status !== 'failed') ||
                        (selectedTaskRunning && selectedTask.status !== 'queued')
                      "
                      @click="selectedTask.status === 'failed' ? retryTask() : startTask()"
                    >
                      {{
                        selectedTask.status === "failed"
                          ? $t("evolution.actions.retry")
                          : selectedTask.status === "created" || selectedTask.status === "queued"
                            ? $t("evolution.actions.start")
                            : selectedTaskRunning
                              ? $t("evolution.actions.running")
                              : selectedTaskTerminal
                                ? $t("evolution.actions.ended")
                                : $t("evolution.actions.start")
                      }}
                    </button>
                    <button
                      class="btn danger"
                      type="button"
                      :disabled="!selectedTaskRunning"
                      @click="cancelTask"
                    >
                      {{ $t("evolution.actions.cancelRun") }}
                    </button>
                    <button class="btn" type="button" @click="refreshSelected">
                      {{ $t("evolution.actions.refresh") }}
                    </button>
                  </div>
                  <div class="run-hint">
                    {{
                      selectedTaskTerminal
                        ? $t("evolution.inspector.hintTerminal")
                        : selectedTask.live
                          ? $t("evolution.inspector.hintLive")
                          : $t("evolution.inspector.hintDemo")
                    }}
                  </div>
                </div>

                <div class="card">
                  <div class="card-head">
                    <div>
                      <div class="card-title">{{ $t("evolution.logs.title") }}</div>
                      <div class="card-sub">{{ $t("evolution.logs.sub") }}</div>
                    </div>
                  </div>
                  <div class="card-body tight">
                    <div v-if="!selectedTask.logs?.length" class="empty" style="padding: 18px">
                      <div class="empty-text">{{ $t("evolution.logs.empty") }}</div>
                    </div>
                    <div v-else class="log">
                      <div
                        v-for="(log, index) in selectedTask.logs"
                        :key="index"
                        class="log-row"
                        :class="log.cls"
                      >
                        <span class="log-time">{{ log.t }}</span>
                        <span class="log-dot"></span>
                        <span class="log-text">{{ log.text }}</span>
                      </div>
                    </div>
                  </div>
                </div>

                <div class="card">
                  <div class="card-head">
                    <div>
                      <div class="card-title">{{ $t("evolution.artifacts.title") }}</div>
                      <div class="card-sub">{{ $t("evolution.artifacts.shortSub") }}</div>
                    </div>
                  </div>
                  <div class="card-body tight">
                    <button
                      v-for="file in (selectedTask.artifacts || []).slice(0, 6)"
                      :key="file"
                      class="artifact artifact-open"
                      type="button"
                      @click="openArtifactPreview(selectedTask, file)"
                    >
                      <span class="artifact-icon" aria-hidden="true">▤</span>
                      <span class="artifact-path">{{ file }}</span>
                    </button>
                    <div
                      v-if="!(selectedTask.artifacts || []).length"
                      class="faint"
                      style="font-size: 10px"
                    >
                      {{ $t("evolution.artifacts.none") }}
                    </div>
                  </div>
                </div>
              </aside>
            </div>
          </template>
        </main>
      </div>
    </div>

    <div v-if="artifactPreview.open" class="overlay open" @click.self="closeArtifactPreview">
      <div class="modal artifact-preview" role="dialog" aria-modal="true">
        <div class="modal-head">
          <div>
            <div class="modal-title">{{ $t("evolution.artifacts.preview") }}</div>
            <div class="modal-sub mono">{{ artifactPreview.path }}</div>
          </div>
          <button
            class="btn icon"
            type="button"
            :aria-label="$t('evolution.actions.close')"
            @click="closeArtifactPreview"
          >
            ×
          </button>
        </div>
        <div class="modal-body artifact-preview-body">
          <div v-if="artifactPreview.loading" class="catalog-empty">
            {{ $t("evolution.artifacts.loading") }}
          </div>
          <div v-else-if="artifactPreview.error" class="catalog-empty">
            {{
              $t("evolution.artifacts.loadFailed", {
                message: artifactPreview.error,
              })
            }}
          </div>
          <pre v-else class="artifact-preview-code">{{ artifactPreview.content }}</pre>
        </div>
      </div>
    </div>

    <div v-if="taskModalOpen" class="overlay open" @click.self="closeTaskModal">
      <div class="modal wide" role="dialog" aria-modal="true">
        <div class="modal-head">
          <div>
            <div class="modal-title">{{ $t("evolution.modal.title") }}</div>
            <div class="modal-sub">{{ $t("evolution.modal.sub") }}</div>
          </div>
          <button
            class="btn icon"
            type="button"
            :aria-label="$t('evolution.actions.close')"
            @click="closeTaskModal"
          >
            ×
          </button>
        </div>
        <div class="modal-body">
          <div class="catalog-grid">
            <div class="catalog-panel">
              <div class="catalog-head">
                <span class="catalog-title">{{ $t("evolution.modal.trajectories") }}</span>
                <span class="catalog-count">
                  {{ $t("evolution.modal.selected", { n: selectedSessions.size }) }}
                </span>
              </div>
              <div class="catalog-tools">
                <div class="search">
                  <span>⌕</span>
                  <input
                    v-model="catalogSearch"
                    :placeholder="$t('evolution.modal.search')"
                    autocomplete="off"
                  />
                </div>
                <button
                  class="btn"
                  type="button"
                  style="height: 28px; padding: 0 8px; font-size: 10px"
                  @click="selectVisible"
                >
                  {{ $t("evolution.actions.selectVisible") }}
                </button>
              </div>
              <div class="catalog-list">
                <div v-if="catalogLoading" class="catalog-empty">
                  {{ $t("evolution.modal.loadingTrajectories") }}
                </div>
                <div v-else-if="catalogError" class="catalog-empty">
                  {{ $t("evolution.modal.loadFailed", { message: catalogError }) }}
                </div>
                <div v-else-if="!filteredTrajectories.length" class="catalog-empty">
                  {{ $t("evolution.modal.noMatch") }}
                </div>
                <template v-else>
                  <template v-for="group in trajectoryGroups" :key="group.projectId">
                    <div class="catalog-group">
                      {{
                        $t("evolution.modal.projectGroup", {
                          project: group.label,
                          n: group.items.length,
                        })
                      }}
                    </div>
                    <label
                      v-for="item in group.items"
                      :key="item.session_id"
                      class="trajectory-row"
                      :class="{ checked: selectedSessions.has(trajectoryKey(item)) }"
                    >
                      <input
                        type="checkbox"
                        :checked="selectedSessions.has(trajectoryKey(item))"
                        @change="toggleSession(item)"
                      />
                      <span>
                        <span class="trajectory-title">{{ item.title || "—" }}</span>
                        <span class="trajectory-meta">
                          <span>{{ item.session_id }}</span>
                          <span class="faint">·</span>
                          <span>
                            {{ $t("evolution.modal.nodes", { n: item.node_count ?? 0 }) }}
                          </span>
                          <span class="faint">·</span>
                          <span>{{ (item.ability_names || []).slice(0, 3).join(", ") }}</span>
                        </span>
                      </span>
                      <span class="trajectory-time">{{ shortDateTime(item.updated_at) }}</span>
                    </label>
                  </template>
                </template>
              </div>
            </div>

            <div class="catalog-panel">
              <div class="catalog-head">
                <span class="catalog-title">{{ $t("evolution.modal.abilities") }}</span>
                <span class="catalog-count">{{ catalog.abilities.length }}</span>
              </div>
              <div class="catalog-list">
                <div v-if="catalogLoading" class="catalog-empty">
                  {{ $t("evolution.modal.loadingAbilities") }}
                </div>
                <div v-else-if="!catalog.abilities.length" class="catalog-empty">
                  {{ $t("evolution.modal.noAbility") }}
                </div>
                <div v-else class="ability-list">
                  <label
                    v-for="item in catalog.abilities"
                    :key="item.full_name"
                    class="ability-option"
                    :class="{ checked: selectedAbility === item.full_name }"
                  >
                    <input
                      type="radio"
                      name="ability"
                      :checked="selectedAbility === item.full_name"
                      @change="selectAbility(item.full_name)"
                    />
                    <span>
                      <span class="ability-name">{{ item.full_name }}</span>
                      <span class="ability-title">{{ item.title || "" }}</span>
                      <span class="ability-meta">
                        {{
                          $t("evolution.modal.skillsMembers", {
                            version: item.version,
                            skills: item.skill_count ?? 0,
                            members: item.member_count ?? 0,
                          })
                        }}
                      </span>
                    </span>
                  </label>
                </div>
              </div>
              <div style="padding: 0 10px 10px">
                <div class="field">
                  <label for="modelEndpoint">{{ $t("evolution.modal.models") }}</label>
                  <select id="modelEndpoint" v-model="modelEndpoint">
                    <option v-for="model in catalog.models" :key="model.name" :value="model.name">
                      {{ model.name }} · {{ model.model_name }}
                    </option>
                    <option value="__custom">{{ $t("evolution.modal.custom") }}</option>
                  </select>
                </div>
                <div v-if="customModelActive" class="field" style="margin-top: 8px">
                  <label for="customModel">{{ $t("evolution.modal.customEndpoint") }}</label>
                  <input
                    id="customModel"
                    v-model="customModel"
                    :placeholder="$t('evolution.modal.customEndpoint')"
                  />
                </div>
                <div class="field" style="margin-top: 8px">
                  <label for="runMode">{{ $t("evolution.modal.runMode") }}</label>
                  <select id="runMode" v-model="runMode">
                    <option value="full">{{ $t("evolution.modal.modeFull") }}</option>
                    <option value="ingest">{{ $t("evolution.modal.modeIngest") }}</option>
                  </select>
                </div>
                <div class="field" style="margin-top: 8px">
                  <label for="taskId">
                    {{ $t("evolution.modal.taskId") }}
                    <span class="faint">{{ $t("evolution.modal.optional") }}</span>
                  </label>
                  <input
                    id="taskId"
                    v-model="taskId"
                    :placeholder="$t('evolution.modal.taskIdPlaceholder')"
                  />
                </div>
              </div>
            </div>
          </div>

          <div class="selection-bar">
            <span>
              {{
                canCreate
                  ? $t("evolution.modal.selectionReady")
                  : $t("evolution.modal.selectionHint")
              }}
            </span>
            <span>
              <b>{{ selectedSessions.size }}</b>
              {{ $t("evolution.modal.trajectoryCount") }}
              <b>{{ selectedProjectCount }}</b>
              {{ $t("evolution.modal.projectCount") }}
              <b>{{ selectedAbilityName || "—" }}</b>
            </span>
          </div>
          <div v-if="formError" class="form-error show">{{ formError }}</div>
        </div>
        <div class="modal-foot">
          <button class="btn" type="button" @click="closeTaskModal">
            {{ $t("evolution.actions.cancel") }}
          </button>
          <button
            class="btn"
            type="button"
            :disabled="!canCreate || submitting"
            @click="createTask()"
          >
            {{ submitting ? $t("evolution.actions.creating") : $t("evolution.actions.create") }}
          </button>
          <button
            class="btn primary"
            type="button"
            :disabled="!canCreate || submitting"
            @click="createTask(true)"
          >
            {{
              submitting ? $t("evolution.actions.creating") : $t("evolution.actions.createAndStart")
            }}
          </button>
        </div>
      </div>
    </div>

    <div class="toast-wrap">
      <div
        v-for="item in toasts"
        :key="item.id"
        class="toast"
        :class="item.kind"
        @click="dismissToast(item.id)"
      >
        {{ item.message }}
      </div>
    </div>
  </div>
</template>

<style scoped>
.evolution-page.is-embedded {
  --bg: var(--color-bg);
  --bg-elevated: var(--color-surface-2);
  --panel: var(--color-surface);
  --panel-2: var(--color-surface-2);
  --panel-3: var(--color-surface-3);
  --border: var(--color-border);
  --border-soft: var(--color-border);
  --text: var(--color-text);
  --muted: var(--color-text-muted);
  --faint: var(--color-text-subtle);
  --accent: var(--color-selected-line);
  --accent-soft: var(--color-selected);
  --green: var(--color-success);
  --green-soft: var(--color-surface-2);
  --amber: var(--color-warn);
  --amber-soft: var(--color-surface-2);
  --red: var(--color-danger);
  --red-soft: var(--color-surface-2);
  --purple: var(--color-selected-line);
  --purple-soft: var(--color-surface-2);
  --shadow: none;
  height: 100%;
  color-scheme: normal;
  background: var(--color-bg);
  color: var(--color-text);
  font-family: inherit;
  font-size: var(--font-ui-body);
}

.evolution-page.is-embedded .app {
  min-width: 0;
}

.evolution-page.is-embedded .shell {
  background: var(--color-bg);
}

.evolution-page.is-embedded .sidebar {
  border-color: var(--color-border);
  background: var(--color-surface);
}

.evolution-page.is-embedded .workspace {
  padding: var(--spacing-3) var(--spacing-4) var(--spacing-4);
}

.evolution-page.is-embedded .content-grid {
  grid-template-columns: minmax(0, 1fr) 18.75rem;
  gap: var(--spacing-3);
}

.evolution-page.is-embedded .card {
  border-color: var(--color-border);
  background: var(--color-surface);
  box-shadow: none;
}

.evolution-page.is-embedded .panel-head {
  display: flex;
  flex: 0 0 auto;
  gap: var(--spacing-4);
  align-items: flex-start;
  justify-content: space-between;
  padding: var(--spacing-4) var(--spacing-4) var(--spacing-3);
  border-bottom: 1px solid var(--color-border);
  background: var(--color-bg);
}

.evolution-page.is-embedded .panel-head-main {
  min-width: 0;
}

.evolution-page.is-embedded .panel-eyebrow {
  color: var(--color-text-muted);
  font-size: var(--font-ui-eyebrow);
  font-weight: 600;
  letter-spacing: 0.12em;
  text-transform: uppercase;
}

.evolution-page.is-embedded .panel-title {
  margin: 0.25rem 0 0;
  font-size: 1.0625rem;
  font-weight: 600;
  letter-spacing: 0;
}

.evolution-page.is-embedded .panel-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 0.5rem;
  align-items: center;
  margin: 0.375rem 0 0;
  color: var(--color-text-subtle);
  font-size: var(--font-ui-eyebrow);
}

.evolution-page.is-embedded .panel-head .top-actions {
  flex-wrap: wrap;
  justify-content: flex-end;
}

@media (max-width: 1200px) {
  .evolution-page.is-embedded .shell {
    grid-template-columns: 15rem minmax(0, 1fr);
  }

  .evolution-page.is-embedded .content-grid {
    grid-template-columns: minmax(0, 1fr);
  }
}

.evolution-page.is-embedded .conn {
  border-color: var(--color-border);
  background: var(--color-surface-2);
  color: var(--color-text-muted);
}

.evolution-page.is-embedded .task-item:hover {
  border-color: var(--color-border);
  background: var(--color-surface-2);
}

.evolution-page.is-embedded .task-item.selected {
  border-color: var(--color-border-strong);
  background: var(--color-selected);
}

.evolution-page.is-embedded .task-item .id {
  color: var(--color-text);
}

.evolution-page.is-embedded .task-head {
  display: none;
}

.evolution-page.is-embedded .stage-rail {
  margin-top: 0;
  border-color: var(--color-border);
  background: var(--color-surface-2);
}

.evolution-page.is-embedded .stage-node {
  background: var(--color-surface);
}

.evolution-page.is-embedded .metric {
  border-color: var(--color-border);
  background: var(--color-surface-2);
}

.evolution-page.is-embedded .metric .v {
  color: var(--color-text);
}

.evolution-page.is-embedded .run-card {
  border-color: var(--color-border);
  background: var(--color-surface-2);
}

.evolution-page.is-embedded .run-model {
  color: var(--color-text);
}

.evolution-page.is-embedded .log-text b {
  color: var(--color-text);
}

.evolution-page.is-embedded .artifact:hover {
  color: var(--color-text);
}

.evolution-page.is-embedded .stage-label,
.evolution-page.is-embedded .stage-note {
  color: var(--color-text-subtle);
}

.evolution-page.is-embedded .stage.done .stage-label,
.evolution-page.is-embedded .stage.active .stage-label {
  color: var(--color-text);
}

.evolution-page.is-embedded .stage.danger .stage-label {
  color: var(--color-danger);
}

.evolution-page.is-embedded .kv .v {
  color: var(--color-text);
}

.evolution-page.is-embedded .task-sub {
  color: var(--color-text-muted);
}

.evolution-page.is-embedded .card-sub,
.evolution-page.is-embedded .run-hint,
.evolution-page.is-embedded .metric .k {
  color: var(--color-text-subtle);
}

.evolution-page.is-embedded .empty {
  border-color: var(--color-border);
  background: var(--color-surface-2);
  color: var(--color-text-subtle);
}

/* Task creation modal: readable scale and theme surfaces. */
.evolution-page.is-embedded .modal.wide {
  width: min(70rem, 96vw);
  font-size: 0.875rem;
}

.evolution-page.is-embedded .modal {
  border-color: var(--color-border);
  background: var(--color-surface);
  color: var(--color-text);
}

.evolution-page.is-embedded .modal-head {
  padding: 1.25rem 1.5rem 1rem;
  border-color: var(--color-border);
}

.evolution-page.is-embedded .modal-title {
  font-size: 1.25rem;
  font-weight: 650;
}

.evolution-page.is-embedded .modal-sub {
  margin-top: 0.375rem;
  color: var(--color-text-muted);
  font-size: 0.875rem;
  line-height: 1.55;
}

.evolution-page.is-embedded .modal-body {
  padding: 1.125rem 1.5rem;
  gap: 1rem;
}

.evolution-page.is-embedded .catalog-grid {
  grid-template-columns: minmax(0, 1fr) 21rem;
  gap: 1rem;
}

.evolution-page.is-embedded .catalog-panel {
  border-color: var(--color-border);
  background: var(--color-surface-2);
}

.evolution-page.is-embedded .catalog-head,
.evolution-page.is-embedded .catalog-tools {
  padding: 0.75rem 0.875rem;
  border-color: var(--color-border);
}

.evolution-page.is-embedded .catalog-title {
  color: var(--color-text);
  font-size: 0.8125rem;
}

.evolution-page.is-embedded .catalog-count,
.evolution-page.is-embedded .catalog-group {
  color: var(--color-text-subtle);
  font-size: 0.75rem;
}

.evolution-page.is-embedded .catalog-list {
  max-height: 27rem;
  padding: 0.375rem 0.5rem 0.625rem;
}

.evolution-page.is-embedded .trajectory-row {
  gap: 0.625rem;
  padding: 0.625rem 0.5rem;
}

.evolution-page.is-embedded .trajectory-row:hover,
.evolution-page.is-embedded .ability-option:hover {
  background: var(--color-surface-3);
}

.evolution-page.is-embedded .trajectory-row.checked,
.evolution-page.is-embedded .ability-option.checked {
  border-color: var(--color-border-strong);
  background: var(--color-selected);
}

.evolution-page.is-embedded .trajectory-title {
  color: var(--color-text);
  font-size: 0.875rem;
  line-height: 1.45;
}

.evolution-page.is-embedded .trajectory-meta,
.evolution-page.is-embedded .trajectory-time {
  color: var(--color-text-subtle);
  font-size: 0.75rem;
}

.evolution-page.is-embedded .ability-list {
  padding: 0.5rem;
  gap: 0.375rem;
}

.evolution-page.is-embedded .ability-option {
  gap: 0.625rem;
  padding: 0.6875rem 0.625rem;
}

.evolution-page.is-embedded .ability-name {
  color: var(--color-text);
  font-size: 0.875rem;
}

.evolution-page.is-embedded .ability-title {
  color: var(--color-text-muted);
  font-size: 0.8125rem;
  margin-top: 0.25rem;
}

.evolution-page.is-embedded .ability-meta {
  color: var(--color-text-subtle);
  font-size: 0.75rem;
  margin-top: 0.25rem;
}

.evolution-page.is-embedded .field label {
  color: var(--color-text-muted);
  font-size: 0.8125rem;
  margin-bottom: 0.375rem;
}

.evolution-page.is-embedded .field input,
.evolution-page.is-embedded .field select {
  height: 2.25rem;
  border-color: var(--color-border);
  background: var(--color-surface);
  color: var(--color-text);
  font-size: 0.8125rem;
}

.evolution-page.is-embedded .selection-bar {
  padding: 0.75rem 0.875rem;
  border-color: var(--color-border);
  background: var(--color-surface-2);
  color: var(--color-text-muted);
  font-size: 0.8125rem;
}

.evolution-page.is-embedded .selection-bar b {
  color: var(--color-text);
  font-size: 0.8125rem;
}

.evolution-page.is-embedded .modal-foot {
  padding: 1rem 1.5rem;
  border-color: var(--color-border);
}

.evolution-page.is-embedded .btn {
  border-color: var(--color-border);
  background: var(--color-surface);
  color: var(--color-text);
}

.evolution-page.is-embedded .btn:hover:not(:disabled) {
  border-color: var(--color-border-strong);
  background: var(--color-surface-2);
}

.evolution-page.is-embedded .btn.icon {
  color: var(--color-text-muted);
}

.evolution-page.is-embedded .modal-foot .btn {
  height: 2.25rem;
  font-size: 0.8125rem;
}

/* Artifacts are read-only: rows are quiet buttons, never download links. */
.artifact-open {
  display: flex;
  width: 100%;
  min-width: 0;
  flex: 1 1 auto;
  align-items: center;
  gap: 0.5rem;
  padding: 0;
  border: 0;
  background: transparent;
  color: var(--color-text-muted);
  cursor: pointer;
  font: 0.75rem var(--mono);
  text-align: left;
}

.artifact .file.artifact-open {
  width: auto;
  flex: 1 1 auto;
}

.artifact-open:hover {
  color: var(--color-text);
}

.artifact-icon {
  color: var(--color-text-subtle);
}

.artifact-path {
  min-width: 0;
  flex: 1 1 auto;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.artifact-preview {
  width: min(60rem, 94vw);
}

.artifact-preview-body {
  display: block;
}

.artifact-preview-code {
  max-height: 62vh;
  margin: 0;
  padding: 1rem;
  overflow: auto;
  border: 1px solid var(--color-border);
  border-radius: 0.5rem;
  background: var(--color-surface-2);
  color: var(--color-text);
  font: 0.75rem/1.6 var(--mono);
  white-space: pre-wrap;
  word-break: break-word;
}

.report-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 0.75rem;
}

.report-section {
  min-width: 0;
  padding: 0.75rem;
  border: 1px solid var(--color-border);
  border-radius: 0.5rem;
  background: var(--color-surface-2);
}

.report-label {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 0.5rem;
  color: var(--color-text-muted);
  font-size: 0.75rem;
  font-weight: 600;
}

.report-label span {
  color: var(--color-text-subtle);
  font-family: var(--mono);
}

.report-list {
  display: grid;
  gap: 0.4rem;
  margin: 0.5rem 0 0;
  padding-left: 1rem;
  color: var(--color-text-muted);
  font-size: 0.8rem;
}

.report-list li {
  min-width: 0;
  overflow-wrap: anywhere;
}

.report-list b {
  margin-right: 0.4rem;
  color: var(--color-text);
  font-weight: 500;
}

.report-notices {
  display: flex;
  flex-wrap: wrap;
  gap: 0.4rem;
  margin-top: 0.75rem;
}

@media (max-width: 900px) {
  .report-grid {
    grid-template-columns: 1fr;
  }
}
</style>
