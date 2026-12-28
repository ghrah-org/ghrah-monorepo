// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

/**
 * 原始 Self-Evolution 工作台页面（evolution.vue）的宿主插件版本。
 *
 * 模板与视觉来自 `original/evolution.vue`；脚本从 `<script setup>` 迁到严格 TS
 * 的 `setup()`：Pinia connection store → `host.connection`，vue-i18n → 内置
 * 文案表，fetch → `host.request`，SSE → 等价的原页 2 秒视图轮询。
 */

import {
  computed,
  defineComponent,
  onMounted,
  onUnmounted,
  reactive,
  ref,
  watch,
  type PropType,
} from "vue";

import { createEvolutionApi, type EvolutionViewHost } from "./api.ts";
import {
  ACTIVE_STATUSES,
  connectionOrigin,
  errorMessage,
  errorString,
  shortDateTime as formatShortDateTime,
  shortTime as formatShortTime,
  statusColor as formatStatusColor,
  statusLabel as formatStatusLabel,
} from "./format.ts";
import { detectEvolutionLocale, createTranslator } from "./messages.ts";
import {
  abilityCatalogItems,
  applyViewToTasks,
  createTaskInput,
  filterTasks,
  filterTrajectories,
  groupTrajectories,
  isTerminalStatus,
  nextSelectedAfterTasks,
  normaliseSummary,
  resolveModelEndpoint,
  selectVisibleKeys,
  selectionSummary,
  toggleSessionKey,
  trajectoryKey,
} from "./model.ts";
import { installEvolutionStyles } from "./styles.ts";
import { ROOT_TEMPLATE } from "./templates.ts";
import type {
  Catalog,
  CoreAbilityGroup,
  EvolutionTask,
  EvolutionTaskView,
  ModelEndpoint,
  RunMode,
  TaskFilter,
  Toast,
  ToastKind,
  TrajectoryItem,
} from "./types.ts";
import { TaskView } from "./task-view.ts";

export const EvolutionView = defineComponent({
  name: "EvolutionView",
  components: { EvolutionTaskView: TaskView },
  props: {
    host: { type: Object as PropType<EvolutionViewHost>, required: true },
    embedded: { type: Boolean, default: false },
  },
  emits: ["close"],
  template: ROOT_TEMPLATE,
  setup(props, { emit }) {
    const locale = detectEvolutionLocale();
    const t = createTranslator(locale);
    const api = createEvolutionApi(props.host);

    const tasks = ref<EvolutionTask[]>([]);
    const selectedView = ref<EvolutionTaskView | null>(null);
    const viewLoading = ref(false);
    const selectedId = ref<string | null>(null);
    const filter = ref<TaskFilter>("all");
    const search = ref("");
    const live = ref(false);
    const loadingTasks = ref(false);

    const taskModalOpen = ref(false);
    const submitting = ref(false);
    const formError = ref("");
    const modelEndpoint = ref("");
    const customModel = ref("");
    const runMode = ref<RunMode>("full");
    const taskId = ref("");

    const toasts = ref<Toast[]>([]);
    let toastSeq = 0;

    const apiError = ref("");

    const catalogLoading = ref(false);
    const catalogError = ref("");
    const catalogSearch = ref("");
    const selectedSessions = ref<Set<string>>(new Set());
    const selectedAbility = ref<string | null>(null);
    const catalog = reactive<Catalog>({ trajectories: [], abilities: [], models: [] });

    const apiBase = computed(() => {
      const href = typeof window !== "undefined" ? window.location.href : "http://localhost/";
      return connectionOrigin(props.host.connection?.url ?? "", href);
    });

    const filteredTasks = computed(() => filterTasks(tasks.value, filter.value, search.value));

    const filteredTrajectories = computed(() =>
      filterTrajectories(catalog.trajectories, catalogSearch.value),
    );
    const trajectoryGroups = computed(() => groupTrajectories(filteredTrajectories.value));

    const selection = computed(() =>
      selectionSummary(
        catalog,
        selectedSessions.value,
        selectedAbility.value,
        modelEndpoint.value,
        customModel.value,
      ),
    );
    const selectedItems = computed(() => selection.value.selectedItems);
    const selectedProjectCount = computed(() => selection.value.selectedProjectCount);
    const canCreate = computed(() => selection.value.canCreate);
    const selectedAbilityName = computed(() => selection.value.selectedAbilityName);
    const customModelActive = computed(() => modelEndpoint.value === "__custom");

    const selectedTask = computed(
      () => tasks.value.find((task) => task.task_id === selectedId.value) ?? null,
    );
    const selectedTaskRunning = computed(() =>
      selectedTask.value ? ACTIVE_STATUSES.has(selectedTask.value.status) : false,
    );

    function statusLabel(status: string): string {
      return formatStatusLabel(status, t);
    }

    function shortTime(iso?: string | null): string {
      return formatShortTime(iso, locale);
    }

    function shortDateTime(iso?: string | null): string {
      return formatShortDateTime(iso, locale);
    }

    let pollTimer: ReturnType<typeof setInterval> | undefined;
    let pollBusy = false;

    function closeEvents(): void {
      if (pollTimer !== undefined) {
        clearInterval(pollTimer);
        pollTimer = undefined;
      }
    }

    function toast(message: string, kind: ToastKind = ""): void {
      const id = ++toastSeq;
      toasts.value.push({ id, message, kind });
      window.setTimeout(() => {
        toasts.value = toasts.value.filter((item) => item.id !== id);
      }, 4200);
    }

    function dismissToast(id: number): void {
      toasts.value = toasts.value.filter((item) => item.id !== id);
    }

    let viewSeq = 0;

    async function loadSelectedView(): Promise<void> {
      const requestedId = selectedId.value;
      if (!requestedId) {
        selectedView.value = null;
        return;
      }
      const seq = ++viewSeq;
      viewLoading.value = true;
      try {
        const detail = await api.getTaskView(requestedId);
        if (seq !== viewSeq || selectedId.value !== requestedId) return;
        selectedView.value = detail;
        tasks.value = applyViewToTasks(tasks.value, detail);
      } catch (error) {
        if (seq !== viewSeq || selectedId.value !== requestedId) return;
        selectedView.value = null;
        toast(t("evolution.toast.refreshFailed", { message: errorString(error) }), "err");
      } finally {
        if (seq === viewSeq) viewLoading.value = false;
      }
    }

    async function loadTasks(notify = false): Promise<void> {
      loadingTasks.value = true;
      try {
        const payload = await api.listTasks();
        tasks.value = payload.items.map(normaliseSummary);
        live.value = true;
        apiError.value = "";
        const next = nextSelectedAfterTasks(tasks.value, selectedId.value);
        if (next.changed) {
          selectedId.value = next.selectedId;
          await loadSelectedView();
        }
        if (notify) toast(t("evolution.toast.refreshed"), "ok");
      } catch (error) {
        live.value = false;
        apiError.value = errorMessage(error);
        if (notify) toast(t("evolution.toast.apiFailed", { message: apiError.value }), "err");
      } finally {
        loadingTasks.value = false;
      }
    }

    async function loadCatalog(): Promise<void> {
      catalogLoading.value = true;
      catalogError.value = "";
      try {
        const [trajectories, groups, models]: [
          TrajectoryItem[],
          CoreAbilityGroup[],
          ModelEndpoint[],
        ] = await Promise.all([api.listTrajectories(), api.listAbilities(), api.listModels()]);
        catalog.trajectories = trajectories;
        catalog.abilities = abilityCatalogItems(groups);
        catalog.models = models;
        modelEndpoint.value = resolveModelEndpoint(models, modelEndpoint.value);
      } catch (error) {
        catalogError.value = errorMessage(error);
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
      selectedSessions.value = toggleSessionKey(selectedSessions.value, trajectoryKey(item));
    }

    function selectAbility(fullName: string): void {
      selectedAbility.value = fullName;
    }

    function selectVisible(): void {
      selectedSessions.value = new Set(selectVisibleKeys(filteredTrajectories.value));
    }

    async function createTask(startAfter = false): Promise<void> {
      formError.value = "";
      if (!canCreate.value) {
        formError.value = t("evolution.modal.createError");
        return;
      }
      submitting.value = true;
      try {
        const input = createTaskInput(selection.value, taskId.value, runMode.value);
        const created = await api.createTask(input);
        closeTaskModal();
        await loadTasks();
        selectedId.value = created.task_id;
        await loadSelectedView();
        if (startAfter) {
          try {
            await api.runAction(created.task_id, "start");
            startEvents(created.task_id);
            toast(t("evolution.toast.createdAndStarted", { id: created.task_id }), "ok");
          } catch (error) {
            toast(t("evolution.toast.startFailed", { message: errorString(error) }), "err");
          }
        } else {
          toast(t("evolution.toast.created", { id: created.task_id }), "ok");
        }
      } catch (error) {
        formError.value = errorMessage(error);
      } finally {
        submitting.value = false;
      }
    }

    async function retryTask(): Promise<void> {
      if (!selectedTask.value) return;
      const id = selectedTask.value.task_id;
      if (!window.confirm(t("evolution.inspector.retryConfirm", { id }))) return;
      try {
        const result = await api.runAction(id, "retry");
        if (result.job === "not_pending") {
          toast(t("evolution.toast.retryFailed", { message: result.status || result.job }), "err");
          return;
        }
        toast(t("evolution.toast.retried"), "ok");
        await loadTasks();
        await refreshSelected();
        startEvents(id);
      } catch (error) {
        toast(t("evolution.toast.retryFailed", { message: errorString(error) }), "err");
      }
    }

    async function refreshSelected(silent = false): Promise<void> {
      if (!selectedTask.value) return;
      await loadSelectedView();
      if (!silent) toast(t("evolution.toast.refreshed"), "ok");
    }

    function selectTask(id: string): void {
      selectedId.value = id;
      const task = tasks.value.find((item) => item.task_id === id);
      if (task && ACTIVE_STATUSES.has(task.status)) startEvents(id);
      void loadSelectedView();
    }

    async function startTask(): Promise<void> {
      if (!selectedTask.value) return;
      const id = selectedTask.value.task_id;
      try {
        const result = await api.runAction(id, "start");
        if (result.job === "not_pending") {
          toast(t("evolution.toast.startFailed", { message: result.status || result.job }), "err");
          return;
        }
        toast(t("evolution.toast.started"), "ok");
        await loadTasks();
        await refreshSelected();
        startEvents(id);
      } catch (error) {
        toast(t("evolution.toast.startFailed", { message: errorString(error) }), "err");
      }
    }

    async function cancelTask(): Promise<void> {
      if (!selectedTask.value) return;
      const id = selectedTask.value.task_id;
      if (!window.confirm(t("evolution.inspector.cancelConfirm", { id }))) return;
      try {
        await api.runAction(id, "cancel");
        toast(t("evolution.toast.cancelRequested"), "");
        await refreshSelected();
      } catch (error) {
        toast(t("evolution.toast.cancelFailed", { message: errorString(error) }), "err");
      }
    }

    async function adoptTask(): Promise<void> {
      if (!selectedTask.value) return;
      const id = selectedTask.value.task_id;
      try {
        await api.runAction(id, "adopt");
        toast(t("evolution.toast.adopted"), "ok");
        await refreshSelected();
      } catch (error) {
        toast(t("evolution.toast.adoptFailed", { message: errorString(error) }), "err");
      }
    }

    async function rollbackTask(): Promise<void> {
      if (!selectedTask.value) return;
      const id = selectedTask.value.task_id;
      try {
        await api.runAction(id, "rollback");
        toast(t("evolution.toast.rolledBack"), "ok");
        await refreshSelected();
      } catch (error) {
        toast(t("evolution.toast.rollbackFailed", { message: errorString(error) }), "err");
      }
    }

    async function pollOnce(taskIdValue: string): Promise<void> {
      if (pollBusy) return;
      const task = tasks.value.find((item) => item.task_id === taskIdValue);
      if (!task) return;
      pollBusy = true;
      try {
        await refreshSelected(true);
        const latest = tasks.value.find((item) => item.task_id === taskIdValue);
        if (!latest || isTerminalStatus(latest.status)) closeEvents();
      } catch {
        closeEvents();
      } finally {
        pollBusy = false;
      }
    }

    function startPolling(taskIdValue: string): void {
      if (pollTimer !== undefined) clearInterval(pollTimer);
      pollTimer = setInterval(() => {
        void pollOnce(taskIdValue);
      }, 2000);
    }

    /**
     * 原始实现优先订阅 `/tasks/{id}/events` 的 SSE，失败后退回 2 秒轮询。
     * 宿主 request 不暴露流式响应与鉴权头，因此这里直接启用同一轮询兜底。
     */
    function startEvents(taskIdValue: string): void {
      closeEvents();
      startPolling(taskIdValue);
    }

    watch(selectedId, (id) => {
      if (!id) {
        closeEvents();
        selectedView.value = null;
        return;
      }
      const task = tasks.value.find((item) => item.task_id === id);
      if (!task) {
        closeEvents();
        selectedView.value = null;
        return;
      }
      if (ACTIVE_STATUSES.has(task.status)) startEvents(id);
      else closeEvents();
    });

    onMounted(() => {
      installEvolutionStyles();
      void loadTasks();
    });

    onUnmounted(() => {
      closeEvents();
    });

    return {
      props,
      emit,
      t,
      tasks,
      selectedView,
      viewLoading,
      selectedId,
      filter,
      search,
      live,
      loadingTasks,
      taskModalOpen,
      submitting,
      formError,
      modelEndpoint,
      customModel,
      runMode,
      taskId,
      toasts,
      apiError,
      catalogLoading,
      catalogError,
      catalogSearch,
      selectedSessions,
      selectedAbility,
      catalog,
      apiBase,
      filteredTasks,
      filteredTrajectories,
      trajectoryGroups,
      selectedItems,
      selectedProjectCount,
      canCreate,
      selectedAbilityName,
      customModelActive,
      selectedTask,
      selectedTaskRunning,
      statusLabel,
      statusColor: formatStatusColor,
      shortTime,
      shortDateTime,
      loadTasks,
      openTaskModal,
      closeTaskModal,
      toggleSession,
      selectAbility,
      selectVisible,
      createTask,
      retryTask,
      refreshSelected,
      selectTask,
      startTask,
      cancelTask,
      adoptTask,
      rollbackTask,
      toast,
      dismissToast,
      trajectoryKey,
      loadSelectedView,
      loadCatalog,
    };
  },
});
