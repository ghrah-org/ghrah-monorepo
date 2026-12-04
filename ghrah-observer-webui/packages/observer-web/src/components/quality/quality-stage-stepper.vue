<!--
SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>

SPDX-License-Identifier: Apache-2.0
-->

<script setup lang="ts">
import type { QualityCheckStatusView, QualityCheckSummaryView } from "@ghrah/protocol";
import { computed } from "vue";
import { useI18n } from "vue-i18n";

const props = defineProps<{
  task: QualityCheckSummaryView;
  status?: QualityCheckStatusView;
}>();

const { t } = useI18n();

const STAGES = ["create", "facts", "agent", "verify", "persist", "verdict"] as const;
const TOTAL_ITEMS = 6;

type NodeState = "idle" | "done" | "active" | "waiting" | "failed" | "interrupted";

type StageNode = {
  key: (typeof STAGES)[number];
  order: number;
  state: NodeState;
  note: string;
  glyph: string;
};

const nodes = computed<StageNode[]>(() => {
  const { task, status } = props;
  const list: StageNode[] = STAGES.map((key, index) => ({
    key,
    order: index + 1,
    state: "idle",
    note: t(`quality.stageSub.${key}`),
    glyph: String(index + 1),
  }));
  const markDone = (until: number) => {
    for (let index = 0; index < until && index < list.length; index += 1) {
      list[index].state = "done";
      list[index].glyph = "✓";
    }
  };
  const itemsDone = status?.progress?.items_done ?? 0;

  if (task.state === "pending") {
    markDone(2);
    list[2].state = "waiting";
    list[2].note = t("quality.note.waitStart");
  } else if (task.state === "queued") {
    markDone(2);
    list[2].state = "active";
    list[2].note = t("quality.note.queued");
  } else if (task.state === "running") {
    const active = 2;
    markDone(active);
    list[active].state = "active";
    list[active].note = `${itemsDone}/${TOTAL_ITEMS}`;
  } else if (task.state === "done") {
    markDone(6);
    const rejected = status?.error?.code === "rejected" || task.verdict === "reject";
    list[5].state = rejected ? "failed" : "done";
    list[5].glyph = rejected ? "✕" : "✓";
    list[5].note = task.verdict ? t(`quality.verdict.${task.verdict}`) : t("quality.note.done");
  } else if (task.state === "failed") {
    markDone(2);
    list[2].state = "failed";
    list[2].glyph = "✕";
    list[2].note = status?.error?.code ?? t("quality.state.failed");
  } else if (task.state === "interrupted") {
    markDone(2);
    list[2].state = "interrupted";
    list[2].glyph = "!";
    list[2].note = t("quality.note.interrupted");
  } else {
    markDone(2);
    list[2].note = t("quality.note.stale");
  }
  return list;
});

const currentNote = computed(() => {
  const { task, status } = props;
  if (task.state === "running") return status?.progress?.current || t("quality.note.running");
  if (task.state === "queued") return t("quality.note.queued");
  if (task.state === "pending") return t("quality.note.waitStart");
  if (task.state === "done") return t("quality.note.done");
  if (task.state === "failed") return status?.error?.detail ?? t("quality.state.failed");
  if (task.state === "interrupted") return t("quality.note.interrupted");
  return t("quality.note.stale");
});

const itemsLabel = computed(() => {
  const done =
    props.task.state === "done" ? TOTAL_ITEMS : (props.status?.progress?.items_done ?? 0);
  return `${done}/${TOTAL_ITEMS}`;
});
</script>

<template>
  <div class="quality-stepper" role="list">
    <div
      v-for="node in nodes"
      :key="node.key"
      :class="['quality-step', `is-${node.state}`]"
      role="listitem"
    >
      <span class="quality-step-node" aria-hidden="true">{{ node.glyph }}</span>
      <span class="quality-step-label">{{ t(`quality.stage.${node.key}`) }}</span>
      <span class="quality-step-note">{{ node.note }}</span>
    </div>
  </div>
  <p class="quality-step-current">
    <span>{{ currentNote }}</span>
    <span class="quality-step-count">{{ itemsLabel }}</span>
  </p>
</template>

<style scoped>
.quality-stepper {
  display: flex;
  padding-top: var(--spacing-2);
}

.quality-step {
  position: relative;
  flex: 1;
  min-width: 0;
  text-align: center;
}

.quality-step::after {
  content: "";
  position: absolute;
  top: 0.7rem;
  left: calc(50% + 0.9rem);
  right: calc(-50% + 0.9rem);
  height: 1px;
  background: var(--color-border);
}

.quality-step:last-child::after {
  display: none;
}

.quality-step-node {
  position: relative;
  z-index: 1;
  display: grid;
  place-items: center;
  width: 1.4rem;
  height: 1.4rem;
  margin: 0 auto;
  border: 1px solid var(--color-border-strong);
  border-radius: 50%;
  background: var(--color-surface);
  color: var(--color-text-subtle);
  font-family: var(--font-ui-code);
  font-size: var(--font-ui-eyebrow);
}

.quality-step-label {
  display: block;
  margin-top: var(--spacing-2);
  color: var(--color-text-muted);
  font-size: var(--font-ui-note);
}

.quality-step-note {
  display: block;
  margin-top: 0.125rem;
  color: var(--color-text-subtle);
  font-family: var(--font-ui-code);
  font-size: var(--font-ui-eyebrow);
  overflow-wrap: anywhere;
}

.quality-step.is-done .quality-step-node {
  border-color: var(--color-success);
  color: var(--color-success);
}

.quality-step.is-done::after {
  background: var(--color-success);
}

.quality-step.is-active .quality-step-node {
  border-color: var(--color-action);
  color: var(--color-action);
  animation: quality-pulse 1.8s ease-in-out infinite;
}

.quality-step.is-waiting .quality-step-node {
  border-color: var(--color-warn);
  color: var(--color-warn);
}

.quality-step.is-failed .quality-step-node {
  border-color: var(--color-danger);
  color: var(--color-danger);
}

.quality-step.is-failed .quality-step-label {
  color: var(--color-danger);
}

.quality-step.is-interrupted .quality-step-node {
  border-color: var(--color-warn);
  color: var(--color-warn);
}

.quality-step-current {
  display: flex;
  gap: var(--spacing-3);
  align-items: baseline;
  margin: var(--spacing-3) 0 0;
  color: var(--color-text-muted);
  font-size: var(--font-ui-note);
}

.quality-step-count {
  margin-left: auto;
  font-family: var(--font-ui-code);
  font-size: var(--font-ui-eyebrow);
  color: var(--color-text-subtle);
}

@keyframes quality-pulse {
  0%,
  100% {
    box-shadow: 0 0 0 0 rgb(27 26 23 / 18%);
  }
  50% {
    box-shadow: 0 0 0 0.25rem rgb(27 26 23 / 6%);
  }
}
</style>
