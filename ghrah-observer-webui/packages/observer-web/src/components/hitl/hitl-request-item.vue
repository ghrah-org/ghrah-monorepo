<!--
SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>

SPDX-License-Identifier: Apache-2.0
-->

<script setup lang="ts">
import type { HitlRequest } from "@ghrah/observer-core";
import { computed, ref } from "vue";
import { useI18n } from "vue-i18n";
import { useObserver } from "@/composables/useObserver";
import UiButton from "@/components/ui/button.vue";

const { t } = useI18n();

const props = defineProps<{
  request: HitlRequest;
  selectable?: boolean;
  selected?: boolean;
  highlighted?: boolean;
  arrival?: string | undefined;
  countdown?: string | undefined;
}>();

const emit = defineEmits<{ toggleSelect: [promiseId: string] }>();

const { sendHitlResponse, rememberShellCommand } = useObserver();

const showRejectForm = ref(false);
const rejectReason = ref("");
const loading = ref(false);
const saveError = ref("");

const toolArgsSummary = computed(() => {
  const args = props.request.toolArgs;
  if (!args) return "";
  if (args.file_path) return String(args.file_path);
  if (args.command) return String(args.command);
  if (args.path) return String(args.path);
  const entries = Object.entries(args).slice(0, 2);
  return entries
    .map(([k, v]) => {
      const val = typeof v === "object" && v !== null ? JSON.stringify(v) : String(v);
      return `${k}=${val.length > 30 ? val.slice(0, 30) + "\u2026" : val}`;
    })
    .join(", ");
});

const contextDesc = computed(() => {
  const ctx = props.request.context;
  if (!ctx) return "";
  return String(ctx.description ?? "");
});

const approvalReason = computed(() => props.request.reason || "");

async function handleApprove() {
  loading.value = true;
  saveError.value = "";
  try {
    if ((await sendHitlResponse(props.request.promiseId, true)) === false) {
      saveError.value = t("hitl.responseFailed");
    }
  } finally {
    loading.value = false;
  }
}

async function handleRemember(kind: "exact" | "class", key: string, label: string) {
  loading.value = true;
  saveError.value = "";
  try {
    await rememberShellCommand(props.request.projectId, kind, key, label);
    await sendHitlResponse(props.request.promiseId, true);
  } catch (error) {
    saveError.value = t("hitl.rememberFailed", {
      error: error instanceof Error ? error.message : String(error),
    });
  } finally {
    loading.value = false;
  }
}

async function handleRejectSubmit() {
  loading.value = true;
  saveError.value = "";
  try {
    if (
      (await sendHitlResponse(props.request.promiseId, false, rejectReason.value || undefined)) ===
      false
    ) {
      saveError.value = t("hitl.responseFailed");
      return;
    }
    showRejectForm.value = false;
    rejectReason.value = "";
  } finally {
    loading.value = false;
  }
}
</script>

<template>
  <li
    class="hitl-request flex flex-col gap-1 p-2 rounded border"
    :class="{ 'hitl-request-highlight': highlighted || selected }"
  >
    <div class="flex items-center gap-2">
      <input
        v-if="selectable"
        type="checkbox"
        class="accent-blue-600"
        :checked="selected"
        :aria-label="t('hitl.selectForBatch')"
        @change="emit('toggleSelect', request.promiseId)"
      />
      <span class="text-amber-500 font-bold text-xs">⏳</span>
      <span class="font-medium text-sm">{{ request.abilityName }}</span>
      <span class="text-gray-400 dark:text-gray-500 text-xs font-mono truncate">{{
        toolArgsSummary
      }}</span>
      <span class="ml-auto text-xs text-gray-500 dark:text-gray-400">{{ request.agentName }}</span>
    </div>

    <p v-if="arrival || countdown" class="hitl-request-time">
      <span v-if="arrival">{{ arrival }}</span>
      <span v-if="countdown">{{ countdown }}</span>
    </p>

    <div v-if="approvalReason" class="text-xs text-amber-600 dark:text-amber-400 pl-5">
      {{ t("hitl.approvalReason") }}: {{ approvalReason }}
    </div>

    <div v-if="contextDesc" class="text-xs text-gray-500 dark:text-gray-400 italic pl-5">
      {{ contextDesc }}
    </div>

    <div v-if="showRejectForm" class="flex flex-col gap-1 pl-5">
      <textarea
        v-model="rejectReason"
        rows="2"
        class="field-reject min-h-8 w-full px-2 py-1 border border-gray-300 dark:border-gray-600 rounded text-xs dark:text-gray-100 dark:placeholder-gray-500 bg-white dark:bg-gray-800 resize-none"
        :placeholder="t('hitl.reasonPlaceholder')"
      />
      <div class="flex gap-2">
        <UiButton variant="danger" :disabled="loading" @click="handleRejectSubmit">
          {{ t("hitl.confirmReject") }}
        </UiButton>
        <UiButton variant="secondary" @click="showRejectForm = false">
          {{ t("common.cancel") }}
        </UiButton>
      </div>
    </div>

    <div v-else class="flex flex-wrap gap-2 pl-5">
      <UiButton variant="primary" :disabled="loading" @click="handleApprove">
        {{ request.shellRemember ? t("hitl.approveOnce") : t("hitl.approve") }}
      </UiButton>
      <template v-if="request.shellRemember">
        <UiButton
          variant="secondary"
          :disabled="loading"
          :title="request.shellRemember.exact_label"
          @click="
            handleRemember(
              'exact',
              request.shellRemember.exact_key,
              request.shellRemember.exact_label,
            )
          "
        >
          {{ t("hitl.rememberExact") }}
        </UiButton>
        <UiButton
          v-if="request.shellRemember.class_key && request.shellRemember.class_label"
          variant="secondary"
          :disabled="loading"
          :title="request.shellRemember.class_label"
          @click="
            handleRemember(
              'class',
              request.shellRemember.class_key,
              request.shellRemember.class_label,
            )
          "
        >
          {{ t("hitl.rememberClass") }}
        </UiButton>
      </template>
      <UiButton variant="danger" :disabled="loading" @click="showRejectForm = true">
        {{ t("hitl.reject") }}
      </UiButton>
    </div>
    <p v-if="saveError" role="alert" class="text-sm pl-5">{{ saveError }}</p>
  </li>
</template>

<style scoped>
.hitl-request {
  border-color: var(--ui-panel-border);
  background: var(--ui-panel);
}

.hitl-request-highlight {
  border-color: var(--ac-write);
}

.hitl-request-time {
  display: flex;
  gap: 0.5rem;
  color: var(--ui-panel-muted);
  font-size: var(--font-ui-note);
}
</style>
