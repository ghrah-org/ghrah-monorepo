<!--
SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>

SPDX-License-Identifier: Apache-2.0
-->

<script setup lang="ts">
import { useHitlStore, useSessionsStore, type HitlRequest } from "@ghrah/observer-core";
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from "vue";
import { useI18n } from "vue-i18n";
import { useObserver } from "@/composables/useObserver";
import HitlRequestItem from "./hitl-request-item.vue";
import UiButton from "@/components/ui/button.vue";

const { t, locale } = useI18n();
const hitl = useHitlStore();
const sessions = useSessionsStore();
const { sendHitlResponse } = useObserver();
const running = ref(new Set<string>());
const failed = ref(new Set<string>());
const now = ref(Date.now());
let timer: ReturnType<typeof setInterval>;
onMounted(() => {
  timer = setInterval(() => {
    now.value = Date.now();
  }, 500);
});
onUnmounted(() => clearInterval(timer));

const groups = computed(() => {
  const sorted = [...hitl.pendingRequests]
    .reverse()
    .sort((a, b) => (b.arrivedAt ?? 0) - (a.arrivedAt ?? 0));
  const bySession = new Map<string, HitlRequest[]>();
  for (const request of sorted) {
    const key = JSON.stringify([request.projectId, request.agentId, request.sessionId ?? null]);
    const list = bySession.get(key);
    if (list) list.push(request);
    else bySession.set(key, [request]);
  }
  return [...bySession.entries()].map(([key, items]) => ({ key, items, agent: items[0]! }));
});

const dateFormat = computed(() => new Intl.DateTimeFormat(locale.value, { timeStyle: "short" }));

watch(
  () => hitl.pendingRequests.map(({ promiseId }) => promiseId),
  async () => {
    const panel = document.getElementById("hitl-bar-panel");
    if (!panel?.scrollTop) return;
    const top = panel.getBoundingClientRect().top;
    const items = [...panel.querySelectorAll<HTMLElement>("li[id]")];
    const anchor =
      items.find((item) => item.contains(document.activeElement)) ??
      items.find((item) => item.getBoundingClientRect().bottom > top);
    if (!anchor) return;
    const position = anchor.getBoundingClientRect().top;
    await nextTick();
    if (panel.contains(anchor)) panel.scrollTop += anchor.getBoundingClientRect().top - position;
  },
);

function arrived(request: HitlRequest): string | undefined {
  return request.arrivedAt === undefined ? undefined : dateFormat.value.format(request.arrivedAt);
}

function sessionLabel(request: HitlRequest): string {
  const sessionId = request.sessionId;
  if (!sessionId) return t("hitl.unknownSession");
  return sessions.getSession({ ...request, sessionId })?.info.name || sessionId;
}

function highlighted(request: HitlRequest): boolean {
  return (request.highlightedUntil ?? 0) > now.value;
}

function remaining(request: HitlRequest): string | undefined {
  if (!request.deadline) return undefined;
  const difference = Date.parse(request.deadline) - now.value;
  if (!Number.isFinite(difference)) return undefined;
  const seconds = Math.max(0, Math.ceil(difference / 1000));
  const minutes = Math.floor(seconds / 60);
  const rest = String(seconds % 60).padStart(2, "0");
  return seconds ? t("hitl.autoReject", { time: `${minutes}:${rest}` }) : t("hitl.expiring");
}

async function approveGroup(key: string, items: HitlRequest[]) {
  if (running.value.has(key)) return;
  running.value.add(key);
  failed.value.delete(key);
  const ids = items.map(({ promiseId }) => promiseId);
  try {
    const results = await Promise.allSettled(ids.map((id) => sendHitlResponse(id, true)));
    if (results.some((result) => result.status === "rejected" || result.value === false)) {
      failed.value.add(key);
    }
  } finally {
    running.value.delete(key);
  }
}
</script>

<template>
  <section v-if="groups.length" class="hitl-inbox p-3" :aria-label="t('hitl.inbox')">
    <section v-for="group in groups" :key="group.key" class="space-y-2 mb-3">
      <header class="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h3 class="font-medium">{{ group.agent.agentName }}</h3>
          <p class="hitl-session">{{ sessionLabel(group.agent) }}</p>
        </div>
        <UiButton
          variant="secondary"
          :disabled="running.has(group.key)"
          @click="approveGroup(group.key, group.items)"
        >
          {{ t("hitl.approveGroup", { count: group.items.length }) }}
        </UiButton>
      </header>
      <p v-if="failed.has(group.key)" role="status">{{ t("hitl.batchFailed") }}</p>
      <ul class="space-y-2">
        <HitlRequestItem
          v-for="request in group.items"
          :id="`hitl-request-${request.promiseId}`"
          :key="request.promiseId"
          tabindex="-1"
          :request="request"
          :highlighted="highlighted(request)"
          :arrival="arrived(request)"
          :countdown="remaining(request)"
          :selected="hitl.selectedIds.has(request.promiseId)"
        />
      </ul>
    </section>
  </section>
</template>

<style scoped>
.hitl-session {
  color: var(--ui-panel-muted);
  font-size: var(--font-ui-note);
  overflow-wrap: anywhere;
}
</style>
