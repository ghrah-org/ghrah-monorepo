<!--
SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>

SPDX-License-Identifier: Apache-2.0
-->

<script setup lang="ts">
import { nextTick, onMounted, onUnmounted, ref, watch } from "vue";
import { useObserver } from "@/composables/useObserver";
import Dashboard from "@/pages/dashboard.vue";
import Evolution from "@/pages/evolution.vue";
import InstanceSettings from "@/pages/instance-settings.vue";
import QualityCheck from "@/pages/quality-check.vue";

type SettingsSection =
  "general" | "agents" | "abilities" | "plugins" | "tasks" | "archived" | "connections";
type AppPage = "workspace" | "quality" | "evolution";
const { error, autoConnect, disconnect } = useObserver();
const page = ref<AppPage>(
  location.hash === "#/quality"
    ? "quality"
    : location.hash === "#/evolution"
      ? "evolution"
      : "workspace",
);
const settingsOpen = ref(false);
const settingsSection = ref<SettingsSection>("general");
const visibleError = ref<string | null>(null);
let errorTimer: ReturnType<typeof setTimeout> | undefined;
let settingsOpener: HTMLElement | null = null;

function syncPage() {
  page.value =
    location.hash === "#/quality"
      ? "quality"
      : location.hash === "#/evolution"
        ? "evolution"
        : "workspace";
}

function closeQuality() {
  location.hash = "";
  syncPage();
}

function closeEvolution() {
  location.hash = "";
  syncPage();
}

watch(
  error,
  (nextError) => {
    if (errorTimer) clearTimeout(errorTimer);
    visibleError.value = nextError;
    if (nextError) {
      errorTimer = setTimeout(() => {
        visibleError.value = null;
        errorTimer = undefined;
      }, 8000);
    }
  },
  { immediate: true },
);

onMounted(async () => {
  window.addEventListener("hashchange", syncPage);
  await autoConnect();
});

onUnmounted(() => {
  window.removeEventListener("hashchange", syncPage);
  if (errorTimer) clearTimeout(errorTimer);
  disconnect();
});

function openSettings(section: SettingsSection = "general") {
  settingsOpener = document.activeElement instanceof HTMLElement ? document.activeElement : null;
  settingsSection.value = section;
  settingsOpen.value = true;
}

async function closeSettings() {
  settingsOpen.value = false;
  await nextTick();
  settingsOpener?.focus();
  settingsOpener = null;
}

function dismissError() {
  if (errorTimer) clearTimeout(errorTimer);
  errorTimer = undefined;
  visibleError.value = null;
}
</script>

<template>
  <div class="app-frame h-screen text-gray-900 dark:text-gray-100">
    <QualityCheck v-if="page === 'quality'" @close="closeQuality" />
    <Evolution v-else-if="page === 'evolution'" @close="closeEvolution" />
    <Dashboard
      v-else
      class="app-workspace"
      :aria-hidden="settingsOpen ? 'true' : undefined"
      :inert="settingsOpen"
      @open-settings="openSettings"
    />
    <div v-if="visibleError" class="app-error-toast" role="alert">
      <span class="app-error-message">{{ visibleError }}</span>
      <button
        type="button"
        class="app-error-dismiss"
        :aria-label="$t('common.close')"
        @click="dismissError"
      >
        <span aria-hidden="true">×</span>
      </button>
    </div>
    <InstanceSettings
      v-if="settingsOpen"
      :initial-section="settingsSection"
      @close="closeSettings"
    />
  </div>
</template>
