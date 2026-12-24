// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

/** QualityPanel 原始模板：项目级工作台、过滤列表、详情与操作。 */

export const PANEL_TEMPLATE = `
<div class="ghrah-quality-root">
<div class="quality-panel">
  <header class="quality-header">
    <div>
      <span class="section-eyebrow">{{ t("quality.eyebrow") }}</span>
      <h2 class="quality-title">
        {{ selectedTask ? selectedTask.target_skill : t("quality.title") }}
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
      <button type="button" class="q-ui-btn is-secondary is-sm" @click="refresh()">
        {{ t("quality.refresh") }}
      </button>
      <button
        type="button"
        class="q-ui-btn is-primary is-sm"
        :disabled="!projectId"
        @click="openCreate"
      >
        {{ t("quality.create") }}
      </button>
    </div>
  </header>

  <p v-if="!projectId" class="quality-notice">{{ t("quality.project.required") }}</p>
  <p v-else-if="!connected" class="quality-notice">
    {{ t("quality.notConnected") }}
  </p>
  <p v-else-if="error" class="quality-notice is-error">
    {{ error }}
  </p>
  <p v-if="flash" class="quality-flash" role="status">{{ flash }}</p>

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
            @click="setFilter(key)"
          >
            {{ filterLabel(key) }}
          </button>
        </div>
      </div>
      <p v-if="loading" class="quality-muted">{{ t("common.loading") }}</p>
      <p v-else-if="filteredTasks.length === 0" class="quality-muted">{{ t("quality.empty") }}</p>
      <ul class="quality-rows">
        <li v-for="task in filteredTasks" :key="task.check_id">
          <button
            type="button"
            :class="['quality-row', { 'is-on': task.check_id === selectedId }]"
            @click="selectTask(task.check_id)"
          >
            <span class="quality-row-top">
              <span :class="['quality-dot', 'is-' + task.state]"></span>
              <span class="quality-row-skill">{{ task.target_skill }}</span>
              <span class="quality-row-time">{{ rowTime(task.created_at) }}</span>
            </span>
            <span class="quality-row-meta">
              <span class="quality-row-id">{{ task.check_id }}</span>
              <span class="quality-row-state">{{ verdictLabel(task.verdict) || stateLabel(task.state) }}</span>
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
          <button
            type="button"
            class="q-ui-btn is-secondary is-sm"
            @click="selectTask(selectedTask.check_id)"
          >
            {{ t("quality.refreshOne") }}
          </button>
          <button
            type="button"
            class="q-ui-btn is-primary is-sm"
            :disabled="!canStart || busyAction !== ''"
            @click="startSelected"
          >
            {{ busyAction === "start" ? t("quality.starting") : t("quality.start") }}
          </button>
          <button
            v-if="canRetry || busyAction === 'retry'"
            type="button"
            class="q-ui-btn is-secondary is-sm"
            :disabled="busyAction !== ''"
            @click="retrySelected"
          >
            {{ busyAction === "retry" ? t("quality.retrying") : t("quality.retry") }}
          </button>
          <button
            v-if="canCancel"
            type="button"
            class="q-ui-btn is-secondary is-sm"
            :disabled="busyAction !== ''"
            @click="cancelSelected"
          >
            {{ t("quality.cancel") }}
          </button>
        </div>

        <div v-if="selectedStatus && selectedStatus.error" class="quality-error">
          <span class="quality-mono">{{ selectedStatus.error.code }}</span>
          <span>{{ selectedStatus.error.detail }}</span>
        </div>

        <QualityStageStepper :task="selectedTask" :status="selectedStatus" :tr="t" />

        <dl class="quality-kv">
          <div>
            <dt>{{ t("quality.kv.created") }}</dt>
            <dd>{{ formatTime(selectedTask.created_at) }}</dd>
          </div>
          <div>
            <dt>{{ t("quality.kv.started") }}</dt>
            <dd>{{ formatTime(selectedStatus && selectedStatus.started_at) }}</dd>
          </div>
          <div>
            <dt>{{ t("quality.kv.finished") }}</dt>
            <dd>{{ formatTime((selectedStatus && selectedStatus.finished_at) || selectedTask.finished_at) }}</dd>
          </div>
          <div>
            <dt>{{ t("quality.kv.model") }}</dt>
            <dd class="quality-mono">{{ (engineInfo && engineInfo.model) || "—" }}</dd>
          </div>
          <div>
            <dt>{{ t("quality.kv.turns") }} / {{ t("quality.kv.toolCalls") }}</dt>
            <dd>{{ engineInfo ? engineInfo.turns + " / " + engineInfo.tool_calls : "—" }}</dd>
          </div>
          <div>
            <dt>{{ t("quality.kv.tokens") }}</dt>
            <dd class="quality-mono">
              {{
                engineInfo
                  ? engineInfo.input_tokens + " in / " + engineInfo.output_tokens + " out"
                  : "—"
              }}
            </dd>
          </div>
        </dl>

        <section class="quality-report-area">
          <template v-if="selectedReport">
            <QualityReport :report="selectedReport" :tr="t" />
          </template>
          <p v-else-if="selectedTask.state === 'done'" class="quality-muted">
            {{ t("quality.report.loading") }}
          </p>
          <p v-else class="quality-note">{{ reportPlaceholder }}</p>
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
    :submit-error="error"
    :endpoints-error="endpointsError"
    :skills-error="skillsError"
    :tr="t"
    @close="closeDialog"
    @submit="submitCreate"
  />
</div>
</div>
`;
