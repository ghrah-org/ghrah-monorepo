<!--
SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>

SPDX-License-Identifier: Apache-2.0
-->

<script setup lang="ts">
import { useAbilityAdminStore } from "@ghrah/observer-core";
import type { AbilityGrantView, AbilityPackageGroupView } from "@ghrah/protocol";
import { computed, ref, watch } from "vue";
import { useI18n } from "vue-i18n";
import UiButton from "@/components/ui/button.vue";

const props = defineProps<{
  projectId: string;
  agentId: string;
  groups: readonly AbilityPackageGroupView[];
  grants: readonly AbilityGrantView[];
  revision: number;
  busy: boolean;
}>();
const emit = defineEmits<{ saved: [] }>();
const { t } = useI18n();
const admin = useAbilityAdminStore();
const selected = ref("");
const members = ref<string[]>([]);
const skills = ref<string[]>([]);
const failed = ref(false);
const options = computed(() =>
  props.groups.flatMap((group) => {
    const alias = group.name ?? group.namespace;
    if (!alias || props.grants.some((grant) => grant.alias === alias)) return [];
    return group.versions.flatMap((version) => {
      const instanceId = version.project?.instance_id;
      if (
        !version.project?.selected ||
        !instanceId ||
        version.problem ||
        props.grants.some((grant) => grant.instance_id === instanceId) ||
        !(version.grantable_operations.length || version.skills.length)
      )
        return [];
      return [
        {
          alias,
          instanceId,
          version,
          label: [group.full_name ?? alias, version.version].filter(Boolean).join(" · "),
        },
      ];
    });
  }),
);
const option = computed(() => options.value.find((item) => item.instanceId === selected.value));
watch(selected, () => {
  members.value = [];
  skills.value = [];
  failed.value = false;
});

async function save() {
  const target = option.value;
  if (props.busy || !target || !(members.value.length || skills.value.length)) return;
  failed.value = false;
  const saved = await admin.replaceGrant(props.projectId, props.agentId, {
    alias: target.alias,
    instance_id: target.instanceId,
    members: members.value,
    allowed_roots: [],
    skill: null,
    skills: skills.value.map((key) => ({
      key,
      body: true,
      assets: null,
      references: null,
      scripts: null,
    })),
    axes: [],
    whole_container: false,
    policy: null,
    expected_revision: props.revision,
  });
  if (saved) {
    selected.value = "";
    emit("saved");
  } else failed.value = true;
}
</script>

<template>
  <details>
    <summary>{{ t("assembly.addGrant.title") }}</summary>
    <p v-if="!options.length">{{ t("assembly.addGrant.empty") }}</p>
    <form v-else @submit.prevent="save">
      <fieldset :disabled="busy">
        <label>
          {{ t("assembly.addGrant.package") }}
          <select v-model="selected">
            <option value="">{{ t("assembly.addGrant.choose") }}</option>
            <option v-for="item in options" :key="item.instanceId" :value="item.instanceId">
              {{ item.label }}
            </option>
          </select>
        </label>
        <template v-if="option">
          <fieldset v-if="option.version.grantable_operations.length">
            <legend>{{ t("assembly.grants.operations") }}</legend>
            <label v-for="key in option.version.grantable_operations" :key="key" class="block">
              <input v-model="members" type="checkbox" :value="key" />
              <code>{{ key }}</code>
            </label>
          </fieldset>
          <fieldset v-if="option.version.skills.length">
            <legend>{{ t("assembly.grants.skills") }}</legend>
            <label v-for="key in option.version.skills" :key="key" class="block">
              <input v-model="skills" type="checkbox" :value="key" />
              <code>{{ key }}</code>
            </label>
          </fieldset>
          <UiButton
            type="submit"
            variant="primary"
            :disabled="busy || !(members.length || skills.length)"
          >
            {{ t("assembly.grants.save") }}
          </UiButton>
        </template>
      </fieldset>
      <p v-if="failed" role="alert">{{ t("assembly.addGrant.failed") }}</p>
    </form>
  </details>
</template>
