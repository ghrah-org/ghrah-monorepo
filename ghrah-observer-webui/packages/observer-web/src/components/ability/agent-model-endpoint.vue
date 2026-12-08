<!--
SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>

SPDX-License-Identifier: Apache-2.0
-->

<script setup lang="ts">
import { agentControlClient, HttpError } from "@ghrah/observer-core";
import type { AgentModelEndpointView } from "@ghrah/protocol";
import { ref, watch } from "vue";
import { useI18n } from "vue-i18n";
import UiButton from "@/components/ui/button.vue";

const props = defineProps<{ projectId: string; agentId: string; projectVersion?: number }>();
const { t } = useI18n();
const view = ref<AgentModelEndpointView | null>(null);
const selected = ref("");
const pending = ref(false);
const saved = ref(false);
const error = ref("");
let request = 0;

function apply(next: AgentModelEndpointView) {
  selected.value = next.endpoint_name ?? "";
  view.value = next;
}

async function load() {
  const current = ++request;
  pending.value = true;
  saved.value = false;
  error.value = "";
  try {
    const next = await agentControlClient(props.projectId).modelEndpoint(props.agentId);
    if (request === current) apply(next);
  } catch {
    if (request === current) {
      view.value = null;
      error.value = t("assembly.model.failed");
    }
  } finally {
    if (request === current) pending.value = false;
  }
}

async function save() {
  const state = view.value;
  if (
    pending.value ||
    !state?.editable ||
    !selected.value ||
    selected.value === state.endpoint_name
  )
    return;
  const current = ++request;
  pending.value = true;
  saved.value = false;
  error.value = "";
  try {
    const next = await agentControlClient(props.projectId).setModelEndpoint(props.agentId, {
      endpoint_name: selected.value,
      expected_endpoint_name: state.endpoint_name,
      expected_revision: state.project_version,
    });
    if (request === current) {
      apply(next);
      saved.value = true;
    }
  } catch (cause) {
    if (request === current) {
      error.value =
        cause instanceof HttpError && cause.status === 409
          ? t("assembly.model.conflict")
          : t("assembly.model.updateFailed");
    }
  } finally {
    if (request === current) pending.value = false;
  }
}

watch(() => props.projectVersion, load, { immediate: true });
</script>

<template>
  <form @submit.prevent="save">
    <p v-if="pending" role="status">{{ t("common.loading") }}</p>
    <template v-if="view">
      <label>
        {{ t("assembly.model.select") }}
        <select v-model="selected" :disabled="pending || !view.editable || !view.endpoints.length">
          <option value="" disabled>{{ t("assembly.model.missing") }}</option>
          <option
            v-if="view.endpoint_name && !view.endpoints.includes(view.endpoint_name)"
            :value="view.endpoint_name"
            disabled
          >
            {{ view.endpoint_name }}
          </option>
          <option v-for="endpoint in view.endpoints" :key="endpoint" :value="endpoint">
            {{ endpoint }}
          </option>
        </select>
      </label>
      <p v-if="!view.editable">{{ t("assembly.model.stopFirst") }}</p>
      <p v-if="!view.endpoints.length">{{ t("assembly.model.empty") }}</p>
      <UiButton
        type="submit"
        variant="primary"
        :disabled="pending || !view.editable || !selected || selected === view.endpoint_name"
      >
        {{ t("agentEntity.saveModel") }}
      </UiButton>
    </template>
    <p v-if="saved" role="status">{{ t("assembly.model.saved") }}</p>
    <template v-if="error">
      <p role="alert">{{ error }}</p>
      <UiButton variant="secondary" :disabled="pending" @click="load">{{
        t("assembly.retry")
      }}</UiButton>
    </template>
  </form>
</template>
