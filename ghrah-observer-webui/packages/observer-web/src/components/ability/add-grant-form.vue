<!--
SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>

SPDX-License-Identifier: Apache-2.0
-->

<script setup lang="ts">
import { useAbilityAdminStore } from "@ghrah/observer-core";
import { computed, ref, watch } from "vue";
import { useI18n } from "vue-i18n";
import BaseModal from "@/components/ui/base-modal.vue";
import UiButton from "@/components/ui/button.vue";
import type { GrantOption } from "./grant-options";

const props = defineProps<{
  projectId: string;
  agentId: string;
  expectedRevision: number | null;
  options: readonly GrantOption[];
  preselected: string | null;
  loading: boolean;
  groupsError: string | null;
  writeError: string | null;
  busy: boolean;
  policyReview: boolean;
}>();
const emit = defineEmits<{ close: []; created: [alias: string]; retry: [] }>();
const admin = useAbilityAdminStore();
const { t } = useI18n();
const selected = ref(props.preselected ?? "");
const operations = ref<string[]>([]);
const skills = ref<string[]>([]);
const saving = ref(false);
const error = ref("");
const radioName = `grant-package-${props.projectId}-${props.agentId}`;
const option = computed(() => props.options.find((item) => item.key === selected.value));
const version = computed(() => (option.value?.reason === null ? option.value.version : undefined));
const needsRoots = computed(() =>
  version.value?.path_operations.some((operation) => operations.value.includes(operation)),
);
const roots = computed(() => version.value?.default_allowed_roots);
const rootsMissing = computed(() => needsRoots.value && roots.value?.length === 0);
const canSave = computed(
  () =>
    !saving.value &&
    !props.busy &&
    !props.loading &&
    !props.groupsError &&
    !rootsMissing.value &&
    props.expectedRevision !== null &&
    version.value?.project?.instance_id &&
    (operations.value.length > 0 || skills.value.length > 0),
);

let initializedSelection = "";
watch(
  () => (version.value ? JSON.stringify([option.value?.key, version.value.project?.digest]) : ""),
  (selection) => {
    if (!selection || selection === initializedSelection) return;
    initializedSelection = selection;
    operations.value = [...(version.value?.grantable_operations ?? [])];
    skills.value = [...(version.value?.skills ?? [])];
  },
  { immediate: true },
);

function close() {
  if (!saving.value) emit("close");
}

async function save() {
  const alias = option.value?.alias;
  const instanceId = version.value?.project?.instance_id;
  const revision = props.expectedRevision;
  if (!canSave.value || !alias || !instanceId || revision === null) return;
  error.value = "";
  saving.value = true;
  try {
    const outcome = await admin.createGrant(props.projectId, props.agentId, {
      alias,
      instance_id: instanceId,
      members: [...operations.value],
      skills: skills.value.map((key) => ({
        key,
        body: true,
        assets: null,
        references: null,
        scripts: null,
      })),
      skill: null,
      allowed_roots: [],
      axes: [],
      policy: null,
      whole_container: false,
      expected_revision: revision,
    });
    if (outcome === "saved") {
      emit("created", alias);
    } else {
      error.value =
        outcome === "failed" && props.writeError
          ? props.writeError
          : t(`assembly.addGrant.errors.${outcome}`);
    }
  } catch {
    error.value = t("assembly.addGrant.errors.failed");
  } finally {
    saving.value = false;
  }
}
</script>

<template>
  <BaseModal
    :title="t('assembly.addGrant.title')"
    size="lg"
    :show-close="!saving"
    :close-on-backdrop="!saving"
    @request-close="close"
  >
    <p v-if="loading" role="status">{{ t("assembly.loading") }}</p>
    <div v-else-if="groupsError">
      <p role="alert">{{ groupsError }}</p>
      <UiButton variant="secondary" @click="emit('retry')">{{ t("assembly.list.retry") }}</UiButton>
    </div>
    <p v-else-if="!options.length">{{ t("assembly.addGrant.empty") }}</p>
    <div v-else class="add-grant-grid">
      <fieldset class="add-grant-fieldset" :disabled="saving">
        <legend>{{ t("assembly.addGrant.packages") }}</legend>
        <label
          v-for="item in options"
          :key="item.key"
          class="add-grant-option"
          :class="{ 'add-grant-option-disabled': item.reason !== null }"
        >
          <input
            v-model="selected"
            type="radio"
            :name="radioName"
            :value="item.key"
            :disabled="item.reason !== null"
            @change="error = ''"
          />
          <span>
            <strong>{{
              item.group.title || item.group.full_name || t("assembly.versions.unreadable")
            }}</strong>
            <small v-if="item.reason">{{ t(`assembly.addGrant.reasons.${item.reason}`) }}</small>
          </span>
        </label>
      </fieldset>
      <div v-if="version" class="add-grant-members">
        <p>{{ t("assembly.addGrant.alias", { alias: option?.alias }) }}</p>
        <fieldset
          v-if="version.grantable_operations.length"
          class="add-grant-fieldset"
          :disabled="saving"
        >
          <legend>{{ t("assembly.addGrant.operations") }}</legend>
          <label
            v-for="operation in version.grantable_operations"
            :key="operation"
            class="add-grant-option"
          >
            <input v-model="operations" type="checkbox" :value="operation" />
            <code>{{ operation }}</code>
          </label>
        </fieldset>
        <fieldset v-if="version.skills.length" class="add-grant-fieldset" :disabled="saving">
          <legend>{{ t("assembly.addGrant.skills") }}</legend>
          <label v-for="skill in version.skills" :key="skill" class="add-grant-option">
            <input v-model="skills" type="checkbox" :value="skill" />
            <code>{{ skill }}</code>
          </label>
        </fieldset>
        <div v-if="needsRoots" class="add-grant-roots">
          <p v-if="rootsMissing">{{ t("assembly.addGrant.rootsMissing") }}</p>
          <template v-else>
            <p>{{ t("assembly.addGrant.roots") }}</p>
            <ul v-if="roots?.length">
              <li v-for="root in roots" :key="root">
                <code>{{ root }}</code>
              </li>
            </ul>
          </template>
        </div>
        <p v-if="policyReview">{{ t("assembly.addGrant.policyReview") }}</p>
      </div>
      <p v-else>{{ t("assembly.addGrant.choosePackage") }}</p>
    </div>
    <p v-if="error" class="add-grant-error" role="alert">{{ error }}</p>
    <template #footer>
      <UiButton variant="secondary" :disabled="saving" @click="close">
        {{ t("common.cancel") }}
      </UiButton>
      <UiButton class="add-grant-submit" variant="primary" :disabled="!canSave" @click="save">
        {{ t(saving ? "assembly.edit.saving" : "assembly.addGrant.submit") }}
      </UiButton>
    </template>
  </BaseModal>
</template>

<style scoped>
.add-grant-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 16rem), 1fr));
  align-items: start;
  gap: 1.25rem;
}

.add-grant-fieldset {
  display: flex;
  min-width: 0;
  flex-direction: column;
  gap: 0.5rem;
  margin: 0;
  padding: 0.75rem;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
}

.add-grant-members {
  display: flex;
  min-width: 0;
  flex-direction: column;
  gap: 0.75rem;
}

.add-grant-members p {
  margin: 0;
}

.add-grant-roots {
  overflow-wrap: anywhere;
}

.add-grant-roots ul {
  margin: 0.25rem 0 0;
  padding-inline-start: 1.25rem;
}

.add-grant-option {
  display: flex;
  align-items: baseline;
  gap: 0.5rem;
  overflow-wrap: anywhere;
}

.add-grant-option small {
  display: block;
  color: var(--color-text-muted);
  font-size: var(--font-ui-note);
}

.add-grant-option-disabled {
  color: var(--color-text-muted);
}

.add-grant-error {
  color: var(--color-danger);
}
</style>
