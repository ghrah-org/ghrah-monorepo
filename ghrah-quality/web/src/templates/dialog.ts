// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

/** QualityCreateDialog 原始模板：端点下拉、按 ability 分组技能、搜索与手工输入。 */

export const DIALOG_TEMPLATE = `
<div class="q-modal-overlay" role="presentation" @click.self="requestClose">
  <div
    class="q-modal is-lg"
    role="dialog"
    aria-modal="true"
    :aria-label="tr('quality.dialog.title')"
    @keydown.esc="requestClose"
  >
    <header class="q-modal-head">
      <h3 class="q-modal-title">{{ tr("quality.dialog.title") }}</h3>
      <button
        type="button"
        class="q-ui-icon-btn"
        :aria-label="tr('common.close')"
        @click="requestClose"
      >
        ×
      </button>
    </header>
    <div class="q-modal-body">
      <label class="quality-field">
        <span>{{ tr("quality.dialog.model") }}</span>
        <select v-if="showEndpointSelect" v-model="modelEndpoint" class="q-ui-select">
          <option value="">{{ tr("quality.dialog.modelDefault") }}</option>
          <option v-for="endpoint in endpoints" :key="endpoint.id" :value="endpoint.name">
            {{ endpoint.name }} · {{ endpoint.modelName }} · {{ endpoint.providerName }}
          </option>
        </select>
        <input
          v-else
          v-model="manualEndpoint"
          type="text"
          class="q-ui-input"
          autocomplete="off"
          :placeholder="tr('quality.dialog.endpointManualPlaceholder')"
        />
      </label>
      <p v-if="endpointsError" class="quality-inline-error">
        {{ tr("quality.dialog.endpointsUnavailable", { detail: endpointsError }) }}
      </p>

      <div class="quality-field">
        <div class="quality-picker-toolbar">
          <span>{{ tr("quality.dialog.abilitySkill") }}</span>
          <button
            v-if="canToggleManual"
            type="button"
            class="quality-link-btn"
            @click="toggleManual"
          >
            {{ manualMode ? tr("quality.dialog.backToPicker") : tr("quality.dialog.manualToggle") }}
          </button>
        </div>

        <template v-if="manualMode">
          <p class="quality-picker-empty quality-manual-hint">{{ tr("quality.dialog.manualHint") }}</p>
          <div class="quality-manual">
            <label class="quality-field">
              <span>{{ tr("quality.dialog.manualAbility") }}</span>
              <input
                v-model="manualAbility"
                type="text"
                class="q-ui-input quality-mono"
                autocomplete="off"
                spellcheck="false"
                placeholder="namespace/name"
              />
            </label>
            <div class="quality-manual-grid">
              <label class="quality-field">
                <span>{{ tr("quality.dialog.manualVersion") }}</span>
                <input
                  v-model="manualVersion"
                  type="text"
                  class="q-ui-input quality-mono"
                  autocomplete="off"
                  spellcheck="false"
                  placeholder="1.0.0"
                />
              </label>
              <label class="quality-field">
                <span>{{ tr("quality.dialog.manualSkill") }}</span>
                <input
                  v-model="manualSkill"
                  type="text"
                  class="q-ui-input quality-mono"
                  autocomplete="off"
                  spellcheck="false"
                />
              </label>
            </div>
          </div>
        </template>

        <template v-else>
          <div class="quality-picker">
            <div class="quality-picker-search">
              <input
                v-model="search"
                type="search"
                class="q-ui-input"
                autocomplete="off"
                :placeholder="tr('quality.dialog.searchPlaceholder')"
                @click.stop
              />
            </div>
            <div v-if="loading" class="quality-picker-empty">{{ tr("common.loading") }}</div>
            <div v-else-if="visibleGroups.length === 0" class="quality-picker-empty">
              {{ tr("quality.dialog.noMatch") }}
            </div>
            <div v-else class="quality-picker-list">
              <div v-for="group in visibleGroups" :key="group.key" class="quality-ability">
                <button type="button" class="quality-ability-row" @click="toggle(group)">
                  <span class="quality-caret" aria-hidden="true">{{
                    expanded.has(group.key) ? "▾" : "▸"
                  }}</span>
                  <span class="quality-ability-title">{{ group.title }}</span>
                  <span class="quality-mono quality-ability-meta">
                    {{ group.ability }}@{{ group.version }}
                  </span>
                  <span class="quality-tag">
                    {{
                      group.origin === "builtin"
                        ? tr("quality.dialog.originBuiltin")
                        : tr("quality.dialog.originInstalled")
                    }}
                  </span>
                  <span class="quality-ability-count">
                    {{ tr("quality.dialog.skillCount", { count: group.skills.length }) }}
                  </span>
                </button>
                <div v-if="expanded.has(group.key)" class="quality-skill-rows">
                  <button
                    v-for="option in group.skills"
                    :key="option.skill"
                    type="button"
                    :class="['quality-skill-row', { 'is-on': isPicked(option) }]"
                    @click="pick(option)"
                  >
                    <span class="quality-skill-mark" aria-hidden="true">{{
                      isPicked(option) ? "✓" : ""
                    }}</span>
                    {{ option.skill }}
                  </button>
                </div>
              </div>
            </div>
          </div>
          <p class="quality-picked">
            <template v-if="picked">
              {{ tr("quality.dialog.picked") }}
              <span class="quality-mono">{{ picked.ability }}@{{ picked.version }}</span>
              · skill <span class="quality-mono">{{ picked.skill }}</span>
            </template>
            <template v-else>{{ tr("quality.dialog.unpicked") }}</template>
          </p>
        </template>
      </div>
      <p v-if="skillsError" class="quality-inline-error">
        {{ tr("quality.dialog.skillsUnavailable", { detail: skillsError }) }}
      </p>

      <div class="quality-field-row">
        <label class="quality-field">
          <span>{{ tr("quality.dialog.maxTurns") }}</span>
          <input v-model="maxTurns" type="number" class="q-ui-input" />
        </label>
        <label class="quality-field">
          <span>{{ tr("quality.dialog.maxToolCalls") }}</span>
          <input v-model="maxToolCalls" type="number" class="q-ui-input" />
        </label>
      </div>

      <label class="quality-check">
        <input v-model="autoStart" type="checkbox" />
        <span>{{ tr("quality.dialog.autoStart") }}</span>
      </label>
      <p class="quality-note">{{ tr("quality.dialog.autoStartHint") }}</p>
      <p v-if="localError || submitError" class="quality-dialog-error">
        {{ localError ?? submitError }}
      </p>
    </div>
    <footer class="q-modal-foot">
      <button type="button" class="q-ui-btn is-secondary is-sm" @click="requestClose">
        {{ tr("common.cancel") }}
      </button>
      <button
        type="button"
        class="q-ui-btn is-primary is-sm"
        :disabled="submitting"
        @click="submit"
      >
        {{ submitting ? tr("common.saving") : tr("common.create") }}
      </button>
    </footer>
  </div>
</div>
`;
