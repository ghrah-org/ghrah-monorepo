<!--
SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>

SPDX-License-Identifier: Apache-2.0
-->
<script setup lang="ts">
import { computed } from "vue";
import { useI18n } from "vue-i18n";
import { formatClock } from "./turn-card-model.js";

const props = defineProps<{ name: string; time: string | number; right?: boolean }>();
const { locale } = useI18n();
const initial = computed(() => Array.from(props.name)[0]?.toLocaleUpperCase(locale.value));
const timeLabel = computed(() => formatClock(props.time, locale.value));
</script>

<template>
  <article class="entry room-message-row" :class="{ 'entry--right': right }" data-room-item>
    <span class="entry-avatar room-message-avatar" aria-hidden="true">{{ initial }}</span>
    <div class="entry-body">
      <div class="entry-meta">
        <span class="entry-author">{{ name }}</span>
        <slot name="meta" />
        <time v-if="timeLabel">{{ timeLabel }}</time>
      </div>
      <div :class="{ bubble: right }"><slot /></div>
    </div>
  </article>
</template>

<style scoped>
.entry--right {
  grid-template-columns: minmax(0, 1fr) var(--room-avatar-size);
}
.entry--right .entry-avatar {
  grid-column: 2;
  grid-row: 1;
}
.entry--right .entry-body {
  grid-column: 1;
  grid-row: 1;
  justify-self: end;
}
.entry-body {
  min-inline-size: 0;
  max-inline-size: 100%;
}
.entry-meta {
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: 0.375rem;
  color: var(--color-text-muted);
  font-size: var(--font-ui-note);
  overflow-wrap: anywhere;
}
.entry-author {
  color: var(--room-avatar-ring, var(--color-text));
  font-weight: 600;
}
.entry--right .entry-meta {
  justify-content: flex-end;
}
.bubble {
  background: var(--color-surface-2);
  border-radius: var(--radius-lg) var(--radius-lg) var(--radius-md);
  padding: var(--spacing-2);
}
</style>
