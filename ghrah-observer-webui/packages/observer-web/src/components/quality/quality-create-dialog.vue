<!--
SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>

SPDX-License-Identifier: Apache-2.0
-->

<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { useI18n } from "vue-i18n";
import BaseModal from "@/components/ui/base-modal.vue";
import UiButton from "@/components/ui/button.vue";
import UiSelect from "@/components/ui/select.vue";
import UiTextField from "@/components/ui/text-field.vue";
import type {
  CreateQualityTaskInput,
  QualityEndpointOption,
  QualitySkillOption,
} from "@/composables/useQualityCheck";

const props = defineProps<{
  endpoints: QualityEndpointOption[];
  skills: QualitySkillOption[];
  loading: boolean;
  submitting: boolean;
  submitError: string | null;
}>();

const emit = defineEmits<{
  close: [];
  submit: [input: CreateQualityTaskInput];
}>();

const { t } = useI18n();

const modelEndpoint = ref(props.endpoints[0]?.name ?? "");
watch(
  () => props.endpoints,
  (list) => {
    if (!modelEndpoint.value && list.length > 0) modelEndpoint.value = list[0]?.name ?? "";
  },
);
const search = ref("");
const expanded = ref<Set<string>>(new Set());
const picked = ref<QualitySkillOption | null>(null);
const maxTurns = ref("12");
const maxToolCalls = ref("40");
const autoStart = ref(false);
const localError = ref<string | null>(null);

type AbilityGroup = {
  key: string;
  ability: string;
  version: string;
  title: string;
  origin: string;
  skills: QualitySkillOption[];
};

const groups = computed<AbilityGroup[]>(() => {
  const keyword = search.value.trim().toLowerCase();
  const map = new Map<string, AbilityGroup>();
  for (const option of props.skills) {
    const key = `${option.ability}@${option.version}`;
    const existing = map.get(key);
    if (existing) {
      existing.skills.push(option);
      continue;
    }
    map.set(key, {
      key,
      ability: option.ability,
      version: option.version,
      title: option.title,
      origin: option.origin,
      skills: [option],
    });
  }
  return [...map.values()].filter((group) => {
    if (!keyword) return true;
    const haystack = [group.ability, group.title, ...group.skills.map((item) => item.skill)]
      .join(" ")
      .toLowerCase();
    return haystack.includes(keyword);
  });
});

const visibleGroups = computed(() => groups.value);

function toggle(group: AbilityGroup): void {
  const next = new Set(expanded.value);
  if (next.has(group.key)) next.delete(group.key);
  else next.add(group.key);
  expanded.value = next;
}

function pick(option: QualitySkillOption): void {
  picked.value = option;
  localError.value = null;
}

function submit(): void {
  if (!picked.value) {
    localError.value = t("quality.dialog.errorPick");
    return;
  }
  localError.value = null;
  emit("submit", {
    ability: picked.value.identity,
    ability_version: picked.value.version,
    skill: picked.value.skill,
    model_endpoint: modelEndpoint.value || null,
    max_turns: Number(maxTurns.value) || null,
    max_tool_calls: Number(maxToolCalls.value) || null,
    auto_start: autoStart.value,
  });
}
</script>

<template>
  <BaseModal :title="t('quality.dialog.title')" size="lg" @request-close="emit('close')">
    <label class="quality-field">
      <span>{{ t("quality.dialog.model") }}</span>
      <UiSelect v-model="modelEndpoint">
        <option value="">{{ t("quality.dialog.modelDefault") }}</option>
        <option v-for="endpoint in endpoints" :key="endpoint.id" :value="endpoint.name">
          {{ endpoint.name }} · {{ endpoint.modelName }} · {{ endpoint.providerName }}
        </option>
      </UiSelect>
    </label>

    <div class="quality-field">
      <span>{{ t("quality.dialog.abilitySkill") }}</span>
      <div class="quality-picker">
        <div class="quality-picker-search">
          <UiTextField
            v-model="search"
            :placeholder="t('quality.dialog.searchPlaceholder')"
            @click.stop
          />
        </div>
        <div v-if="loading" class="quality-picker-empty">{{ t("common.loading") }}</div>
        <div v-else-if="visibleGroups.length === 0" class="quality-picker-empty">
          {{ t("quality.dialog.noMatch") }}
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
                    ? t("quality.dialog.originBuiltin")
                    : t("quality.dialog.originInstalled")
                }}
              </span>
              <span class="quality-ability-count">
                {{ t("quality.dialog.skillCount", { count: group.skills.length }) }}
              </span>
            </button>
            <div v-if="expanded.has(group.key)" class="quality-skill-rows">
              <button
                v-for="option in group.skills"
                :key="option.skill"
                type="button"
                :class="[
                  'quality-skill-row',
                  { 'is-on': picked?.ability === option.ability && picked?.skill === option.skill },
                ]"
                @click="pick(option)"
              >
                <span class="quality-skill-mark" aria-hidden="true">{{
                  picked?.ability === option.ability && picked?.skill === option.skill ? "✓" : ""
                }}</span>
                {{ option.skill }}
              </button>
            </div>
          </div>
        </div>
      </div>
      <p class="quality-picked">
        <template v-if="picked">
          {{ t("quality.dialog.picked") }}
          <span class="quality-mono">{{ picked.ability }}@{{ picked.version }}</span>
          · skill <span class="quality-mono">{{ picked.skill }}</span>
        </template>
        <template v-else>{{ t("quality.dialog.unpicked") }}</template>
      </p>
    </div>

    <div class="quality-field-row">
      <label class="quality-field">
        <span>{{ t("quality.dialog.maxTurns") }}</span>
        <UiTextField v-model="maxTurns" type="number" />
      </label>
      <label class="quality-field">
        <span>{{ t("quality.dialog.maxToolCalls") }}</span>
        <UiTextField v-model="maxToolCalls" type="number" />
      </label>
    </div>

    <label class="quality-check">
      <input v-model="autoStart" type="checkbox" />
      <span>{{ t("quality.dialog.autoStart") }}</span>
    </label>
    <p class="quality-note">{{ t("quality.dialog.autoStartHint") }}</p>
    <p v-if="localError || submitError" class="quality-dialog-error">
      {{ localError ?? submitError }}
    </p>

    <template #footer>
      <UiButton variant="secondary" size="sm" @click="emit('close')">
        {{ t("common.cancel") }}
      </UiButton>
      <UiButton variant="primary" size="sm" :disabled="submitting" @click="submit">
        {{ submitting ? t("common.saving") : t("common.create") }}
      </UiButton>
    </template>
  </BaseModal>
</template>

<style scoped>
.quality-field {
  display: flex;
  flex-direction: column;
  gap: 0.25rem;
  margin-bottom: var(--spacing-3);
  color: var(--color-text-muted);
  font-size: var(--font-ui-note);
}

.quality-field-row {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: var(--spacing-3);
}

.quality-picker {
  overflow: hidden;
  border: 1px solid var(--color-border-strong);
  border-radius: var(--radius-md);
  background: var(--color-bg);
}

.quality-picker-search {
  padding: 0.375rem;
  border-bottom: 1px solid var(--color-border);
}

.quality-picker-empty {
  padding: 0.75rem;
  color: var(--color-text-subtle);
  font-size: var(--font-ui-note);
}

.quality-picker-list {
  max-height: 14rem;
  overflow-y: auto;
  padding: 0.25rem;
}

.quality-ability-row {
  display: flex;
  gap: 0.5rem;
  align-items: center;
  width: 100%;
  padding: 0.375rem 0.5rem;
  border: 0;
  border-radius: var(--radius-md);
  background: transparent;
  color: var(--color-text-muted);
  text-align: left;
  cursor: pointer;
}

.quality-ability-row:hover {
  background: var(--color-surface);
}

.quality-caret {
  width: 0.625rem;
  color: var(--color-text-subtle);
  font-size: 0.625rem;
}

.quality-ability-title {
  color: var(--color-text);
  font-size: var(--font-ui-note);
}

.quality-ability-meta {
  color: var(--color-text-subtle);
}

.quality-tag {
  padding: 0 0.375rem;
  border: 1px solid var(--color-border);
  border-radius: 999px;
  color: var(--color-text-subtle);
  font-size: var(--font-ui-eyebrow);
}

.quality-ability-count {
  margin-left: auto;
  color: var(--color-text-subtle);
  font-size: var(--font-ui-eyebrow);
}

.quality-skill-rows {
  display: flex;
  flex-direction: column;
  padding: 0 0 0.25rem 1.625rem;
}

.quality-skill-row {
  display: flex;
  gap: 0.5rem;
  align-items: center;
  padding: 0.25rem 0.5rem;
  border: 1px solid transparent;
  border-radius: var(--radius-md);
  background: transparent;
  color: var(--color-text-muted);
  font-family: var(--font-ui-code);
  font-size: var(--font-ui-eyebrow);
  text-align: left;
  cursor: pointer;
}

.quality-skill-row:hover {
  background: var(--color-surface);
  color: var(--color-text);
}

.quality-skill-row.is-on {
  border-color: var(--color-border-strong);
  background: var(--color-selected);
  color: var(--color-text);
}

.quality-skill-mark {
  width: 0.75rem;
  color: var(--color-success);
}

.quality-picked {
  min-height: 1.25rem;
  margin: 0;
  color: var(--color-text-subtle);
  font-size: var(--font-ui-eyebrow);
}

.quality-mono {
  color: var(--color-text-muted);
  font-family: var(--font-ui-code);
  font-size: var(--font-ui-eyebrow);
}

.quality-check {
  display: flex;
  gap: var(--spacing-2);
  align-items: center;
  color: var(--color-text-muted);
  font-size: var(--font-ui-note);
}

.quality-note {
  margin: var(--spacing-2) 0 0;
  color: var(--color-text-subtle);
  font-size: var(--font-ui-eyebrow);
}

.quality-dialog-error {
  margin: var(--spacing-2) 0 0;
  padding: 0.375rem 0.5rem;
  border: 1px solid var(--color-danger);
  border-radius: var(--radius-md);
  color: var(--color-danger);
  font-size: var(--font-ui-eyebrow);
}
</style>
