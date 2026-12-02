<!--
SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>

SPDX-License-Identifier: Apache-2.0
-->

<script setup lang="ts">
import { useHitlStore } from "@ghrah/observer-core";
import { computed } from "vue";
import { useI18n } from "vue-i18n";
import HitlInbox from "./hitl-inbox.vue";
import UiButton from "@/components/ui/button.vue";

const { t } = useI18n();
const hitl = useHitlStore();
const count = computed(() => hitl.pendingRequests.length);
const agents = computed(() => {
  const byAgent = new Map<string, { key: string; name: string; count: number }>();
  for (const request of hitl.pendingRequests) {
    const key = JSON.stringify([request.projectId, request.agentId]);
    const badge = byAgent.get(key) ?? { key, name: request.agentName, count: 0 };
    badge.count += 1;
    byAgent.set(key, badge);
  }
  return [...byAgent.values()];
});

function focusInbox() {
  const panel = document.getElementById("hitl-bar-panel");
  panel?.scrollIntoView?.({ block: "nearest" });
  panel?.focus({ preventScroll: true });
}
</script>

<template>
  <footer v-if="count > 0" class="hitl-dock">
    <div class="hitl-bar">
      <div class="hitl-bar-summary" aria-live="polite">
        <strong>{{ t("hitl.bar.pending", { count }) }}</strong>
        <span v-for="agent in agents" :key="agent.key" class="hitl-agent-badge">
          {{ agent.name }} ×{{ agent.count }}
        </span>
      </div>
      <UiButton variant="secondary" aria-controls="hitl-bar-panel" @click="focusInbox">
        {{ t("hitl.inbox") }}
      </UiButton>
    </div>
    <div id="hitl-bar-panel" tabindex="-1" class="hitl-bar-panel">
      <HitlInbox />
    </div>
  </footer>
</template>

<style scoped>
.hitl-dock {
  display: flex;
  flex-direction: column;
  max-height: 18rem;
  overflow: hidden;
  border-top: 1px solid var(--ui-panel-border);
  background: var(--ui-panel);
}

.hitl-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 0.5rem;
  padding: 0.375rem 0.75rem;
}

.hitl-bar-summary {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 0.375rem;
  min-width: 0;
  font-size: var(--font-ui-note);
}

.hitl-agent-badge {
  color: var(--ui-panel-muted);
  white-space: nowrap;
}

.hitl-bar-panel {
  min-height: 0;
  overflow: hidden auto;
  border-top: 1px solid var(--ui-panel-border);
}
</style>
