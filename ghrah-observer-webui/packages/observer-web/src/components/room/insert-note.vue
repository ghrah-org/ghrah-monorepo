<!--
SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>

SPDX-License-Identifier: Apache-2.0
-->
<script setup lang="ts">
import type { TranscriptEntryView } from "@ghrah/protocol";
import { useI18n } from "vue-i18n";
import { firstLine } from "./turn-card-model.js";

defineProps<{
  entry: TranscriptEntryView;
  step?: number;
}>();
const { t } = useI18n();
</script>

<template>
  <p class="insert-note--inline" data-insert-mode="inline" :data-injection-step="step">
    <span class="insert-anchor">{{
      step === undefined
        ? t("room.insert.waitingEntry", { excerpt: firstLine(entry.content) })
        : t("room.insert.inline", { n: step, excerpt: firstLine(entry.content) })
    }}</span>
  </p>
</template>
<style scoped>
.insert-note--inline {
  margin: 0;
  color: var(--color-text-muted);
  font-size: var(--font-ui-note);
}
</style>
