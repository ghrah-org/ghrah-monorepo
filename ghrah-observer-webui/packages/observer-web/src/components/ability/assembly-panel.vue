<!--
SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>

SPDX-License-Identifier: Apache-2.0
-->

<script setup lang="ts">
import {
  agentControlClient,
  useAbilityAdminStore,
  useAbilityPackagesStore,
  useAgentsStore,
  useProjectsStore,
} from "@ghrah/observer-core";
import { computed, onActivated, onDeactivated, onMounted, onUnmounted, ref, watch } from "vue";
import { useI18n } from "vue-i18n";
import AssemblyDetail from "./assembly-detail.vue";
import { runtimeStatusKey } from "./agent-status";
import { surfaceStatus } from "./surface-status";
import UiBadge from "@/components/ui/badge.vue";
import UiButton from "@/components/ui/button.vue";

/** 列表一次预取的 Agent 上限；其余行点开时再读。 */
const PREFETCH_LIMIT = 20;

const props = defineProps<{ projectId: string }>();
const admin = useAbilityAdminStore();
const packages = useAbilityPackagesStore();
const agents = useAgentsStore();
const projects = useProjectsStore();
const { t } = useI18n();
const selectedId = ref("");
const availabilityById = ref<Record<string, string>>({});
let shown = false;
let availabilityRequest = 0;
let refreshTimer: ReturnType<typeof setTimeout> | undefined;

const project = computed(() => projects.projects.get(props.projectId) ?? null);
const rows = computed(() => {
  const fromProject = (project.value?.agents ?? [])
    .map((spec) => ({
      agentId: spec.agent_id ?? "",
      name: spec.name,
      runtime: spec.runtime_status ?? "",
      desired: spec.desired_state ?? "",
    }))
    .filter((row) => row.agentId);
  const source = fromProject.length
    ? fromProject
    : agents.agentsForProject(props.projectId).map((agent) => ({
        agentId: agent.agentId,
        name: agent.agentName,
        runtime: agent.runtimeStatus,
        desired: "",
      }));
  return source.map((row) => {
    const live = agents.getAgent({ projectId: props.projectId, agentId: row.agentId });
    const availability = availabilityById.value[row.agentId];
    let runtime = live?.runtimeStatus || row.runtime;
    if (live?.status !== "active" && runtime !== "starting") {
      if (availability === "online") runtime = "running";
      if (availability === "offline" && (runtime === "running" || runtime === "pending"))
        runtime = "stopped";
    }
    const record = admin.record(props.projectId, row.agentId);
    const loaded = (record?.loadedAt ?? null) !== null;
    const view = record?.admin ?? null;
    const starting =
      runtime === "starting" || (availability === "starting" && live?.status !== "active");
    // 未加载且未失败（含「预取还没落」与「从未请求过」）一律按读取中展示，不当作 0。
    const failed = !loaded && record?.failed === true;
    return {
      agentId: row.agentId,
      name: live?.agentName || row.name,
      runtime,
      starting,
      desiredRunning: row.desired === "running",
      running: !starting && (runtime === "running" || runtime === "active"),
      loaded,
      loading: !loaded && !failed,
      unavailable: failed,
      failed,
      grantCount: view?.grants.length ?? 0,
      toolCount: view?.surface.effective.length ?? 0,
      needsRestart: loaded && view !== null && surfaceStatus(view) === "restart",
      stale: loaded && record?.stale === true,
    };
  });
});
const runningCount = computed(() => rows.value.filter((row) => row.running).length);
const startingCount = computed(() => rows.value.filter((row) => row.starting).length);
const liveStarting = computed(() =>
  agents.agentsForProject(props.projectId).some((agent) => agent.runtimeStatus === "starting"),
);
const recoveryTotal = computed(() => {
  const desired = rows.value.filter((row) => row.desiredRunning || row.starting).length;
  return desired || rows.value.length;
});
const rowAgentIds = computed(() => rows.value.map((row) => row.agentId));
const prefetchSignature = computed(() => rowAgentIds.value.join("\u0000"));
const treeEnabled = computed(() => packages.status?.features.tree === true);
const prefetchLimited = computed(
  () => treeEnabled.value && rowAgentIds.value.length > PREFETCH_LIMIT,
);
const statusKey = computed(() => {
  const status = packages.status;
  if (!status) return "assembly.statusUnavailable";
  if (status.legacy_deprecated || status.ability_source === "legacy")
    return "assembly.statusLegacy";
  if (status.features.tree) return "assembly.statusBuiltin";
  return "assembly.statusUnavailable";
});

/** 面板可见且服务端支持能力树时，预取列表行；预取自身会跳过已加载项。 */
function prefetchRows() {
  if (!shown || !treeEnabled.value) return;
  void admin.prefetch(props.projectId, rowAgentIds.value);
}

/** 读取列表运行态；恢复中的 Agent 由 Subject 标记为 starting。 */
function loadAvailability(projectId = props.projectId) {
  clearTimeout(refreshTimer);
  const request = ++availabilityRequest;
  void agentControlClient(projectId)
    .list()
    .then((list) => {
      if (!shown || props.projectId !== projectId || request !== availabilityRequest) return;
      availabilityById.value = Object.fromEntries(
        list.agents.map((item) => [item.specification.agent_id, item.runtime.availability]),
      );
      // 页面在恢复中途打开、错过进度事件时，补读直到没有启动中的实例。
      if (list.agents.some((item) => item.runtime.availability === "starting")) {
        refreshTimer = setTimeout(() => loadAvailability(projectId), 2000);
      }
    })
    .catch(() => {
      if (request === availabilityRequest) availabilityById.value = {};
    });
}

function retry(agentId: string) {
  void admin.load(props.projectId, agentId);
}

/** 详情删除成功后清空选中；列表本身由 project_agent_removed 事件推进。 */
function onDeleted() {
  selectedId.value = "";
}

function show() {
  if (shown) return;
  shown = true;
  packages.setAssemblyVisible(true);
  loadAvailability();
  prefetchRows();
}

function hide() {
  if (!shown) return;
  shown = false;
  availabilityRequest++;
  clearTimeout(refreshTimer);
  packages.setAssemblyVisible(false);
}

watch(prefetchSignature, prefetchRows);
watch(treeEnabled, prefetchRows);
watch([() => props.projectId, () => project.value?.version, liveStarting], () => {
  clearTimeout(refreshTimer);
  availabilityRequest++;
  availabilityById.value = {};
  if (shown && !liveStarting.value) loadAvailability();
});

watch(
  () => admin.focus,
  (focus) => {
    if (focus?.projectId === props.projectId) selectedId.value = focus.agentId;
  },
  { immediate: true },
);

watch(
  () => props.projectId,
  (projectId, previous) => {
    if (previous === undefined) return;
    const focus = admin.focus;
    selectedId.value = focus?.projectId === projectId ? focus.agentId : "";
  },
);

onMounted(show);
onActivated(show);
onDeactivated(hide);
onUnmounted(hide);
</script>

<template>
  <section class="assembly-panel">
    <header class="assembly-status">
      <div class="assembly-status-facts">
        <p>{{ t(statusKey) }}</p>
        <p>{{ t("assembly.headerAgents", { count: rows.length }) }}</p>
        <p>{{ t("assembly.headerRunning", { count: runningCount }) }}</p>
        <p v-if="startingCount > 0">
          {{ t("assembly.headerStarting", { count: startingCount, total: recoveryTotal }) }}
        </p>
      </div>
      <p v-if="packages.status?.reason" class="assembly-note">
        {{ t("assembly.reason", { reason: packages.status.reason }) }}
      </p>
      <p v-if="packages.loading" class="assembly-state">{{ t("assembly.loading") }}</p>
      <p v-if="packages.failed" class="assembly-state assembly-state-alert" role="alert">
        {{ t("assembly.loadFailed") }}
      </p>
      <UiButton v-if="packages.failed" type="button" variant="secondary" @click="packages.load()">
        {{ t("assembly.retry") }}
      </UiButton>
    </header>
    <div class="assembly-body">
      <div class="assembly-agents">
        <h2>{{ t("assembly.agents") }}</h2>
        <p v-if="prefetchLimited" class="assembly-note">
          {{
            t("assembly.list.prefetchLimited", {
              shown: PREFETCH_LIMIT,
              total: rowAgentIds.length,
            })
          }}
        </p>
        <p v-if="rows.length === 0" class="assembly-state assembly-state-empty">
          {{ t("assembly.emptyAgents") }}
        </p>
        <ul v-else class="assembly-agent-list">
          <li v-for="row in rows" :key="row.agentId">
            <div
              class="assembly-agent"
              :class="{ 'assembly-agent-selected': selectedId === row.agentId }"
            >
              <button
                type="button"
                class="assembly-agent-select"
                :aria-pressed="selectedId === row.agentId"
                @click="selectedId = row.agentId"
              >
                <strong>{{ row.name }}</strong>
                <span>
                  {{
                    row.starting
                      ? t("assembly.agent.availability.starting")
                      : t(`assembly.agent.status.${runtimeStatusKey(row.runtime)}`)
                  }}
                </span>
                <span v-if="row.loading">{{ t("assembly.list.loading") }}</span>
                <span v-else-if="row.unavailable">{{ t("assembly.list.unavailable") }}</span>
                <template v-else>
                  <span>{{ t("assembly.grantCount", { count: row.grantCount }) }}</span>
                  <span>{{ t("assembly.toolCount", { count: row.toolCount }) }}</span>
                </template>
                <UiBadge v-if="row.needsRestart">{{ t("assembly.needsRestart") }}</UiBadge>
                <UiBadge v-if="row.stale" variant="accent">{{ t("assembly.unread") }}</UiBadge>
              </button>
              <UiButton
                v-if="row.failed"
                type="button"
                variant="secondary"
                size="xs"
                class="assembly-agent-retry"
                @click="retry(row.agentId)"
              >
                {{ t("assembly.list.retry") }}
              </UiButton>
            </div>
          </li>
        </ul>
      </div>
      <div class="assembly-main">
        <p v-if="!selectedId" class="assembly-state assembly-state-empty">
          {{ t("assembly.selectAgent") }}
        </p>
        <AssemblyDetail
          v-else
          :project-id="projectId"
          :agent-id="selectedId"
          @deleted="onDeleted"
        />
      </div>
    </div>
  </section>
</template>

<style scoped>
.assembly-panel {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-width: 0;
  overflow: hidden;
  background: var(--color-surface);
  color: var(--color-text);
  font-size: var(--font-ui-body);
}

.assembly-status,
.assembly-agents,
.assembly-main {
  min-width: 0;
  overflow-wrap: anywhere;
}

.assembly-status {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.75rem 1rem;
  padding: 0.75rem 1rem;
  border-bottom: 1px solid var(--color-border);
}

.assembly-status-facts {
  display: flex;
  flex-wrap: wrap;
  gap: 0.25rem 1rem;
}

.assembly-status-facts p,
.assembly-note,
.assembly-agents h2,
.assembly-state {
  margin: 0;
}

.assembly-status-facts p,
.assembly-note,
.assembly-agent span {
  color: var(--color-text-muted);
  font-size: var(--font-ui-note);
  line-height: 1.5;
}

.assembly-state,
.assembly-note {
  flex-basis: 100%;
}

.assembly-state {
  padding: 0.75rem 1rem;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  background: var(--color-surface-2);
  color: var(--color-text-muted);
  font-size: var(--font-ui-note);
  line-height: 1.5;
}

.assembly-state-alert {
  border-color: var(--color-danger);
  background: color-mix(in srgb, var(--color-danger) 12%, var(--color-surface));
  color: var(--color-danger);
}

.assembly-state-empty {
  background: var(--color-surface);
  text-align: center;
}

.assembly-body {
  display: grid;
  grid-template-columns: 16rem minmax(0, 1fr);
  min-height: 0;
  flex: 1;
}

.assembly-agents,
.assembly-main {
  display: flex;
  min-height: 0;
  flex-direction: column;
  gap: 0.75rem;
  padding: 0.75rem 1rem;
  overflow: auto;
}

.assembly-agents {
  border-right: 1px solid var(--color-border);
}

.assembly-agents h2 {
  color: var(--color-text);
  font-size: var(--font-ui-body);
  font-weight: 600;
}

.assembly-agent-list {
  display: flex;
  min-width: 0;
  flex-direction: column;
  gap: 0.5rem;
  margin: 0;
  padding: 0;
  list-style: none;
}

.assembly-agent {
  display: flex;
  width: 100%;
  min-width: 0;
  align-items: center;
  gap: 0.25rem 0.75rem;
  padding: 0.75rem;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  background: var(--color-surface);
  color: var(--color-text);
}

.assembly-agent-select {
  display: flex;
  min-width: 0;
  flex: 1;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.25rem 0.75rem;
  padding: 0;
  border: 0;
  background: transparent;
  color: inherit;
  text-align: start;
  cursor: pointer;
}

.assembly-agent-retry {
  flex: none;
}

.assembly-agent:hover {
  border-color: var(--color-border-strong);
}

.assembly-agent-selected,
.assembly-agent-selected:hover {
  border-color: var(--color-selected-line);
  background: var(--color-selected);
}

.assembly-agent strong {
  min-width: 0;
  font-weight: 600;
}

@media (max-width: 960px) {
  .assembly-body {
    grid-template-columns: minmax(0, 1fr);
  }

  .assembly-agents {
    border-right: 0;
    border-bottom: 1px solid var(--color-border);
  }
}
</style>
