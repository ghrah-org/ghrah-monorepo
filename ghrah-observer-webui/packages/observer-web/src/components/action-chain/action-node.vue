<!--
SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>

SPDX-License-Identifier: Apache-2.0
-->

<script setup lang="ts">
import type { ActionNode } from "@ghrah/protocol";
import { computed } from "vue";
import { useI18n } from "vue-i18n";
import { chainToken, nodeClass, nodeStatus } from "./ability-class.js";
import type { LayoutNode } from "./layout-graph.js";
import { DEFAULT_NODE_WIDTH } from "./layout-graph.js";

const { locale, t } = useI18n();

const props = defineProps<{
  layoutNode: LayoutNode;
  selected: boolean;
}>();

const emit = defineEmits<{ select: [nodeId: string] }>();

const CARD_HEIGHT = 48;
const NODE_WIDTH = DEFAULT_NODE_WIDTH;

const node = computed<ActionNode>(() => props.layoutNode.node);
const cls = computed(() => nodeClass(node.value));
const status = computed(() => nodeStatus(node.value));
const kindLabel = computed(() => t(`room.verb.${cls.value}`));
const abilitySummary = computed(() => node.value.ability_names.join(", "));
const statusLabel = computed(() =>
  status.value === "running" || status.value === "failed"
    ? t(`room.node.status.${status.value}`)
    : "",
);
const caption = computed(() => {
  if (statusLabel.value) return `${kindLabel.value} · ${statusLabel.value}`;
  if (cls.value === "compact") return kindLabel.value;
  return abilitySummary.value || kindLabel.value;
});
const timeStr = computed(() => {
  const ts = node.value.timestamp;
  if (!ts) return "";
  const d = new Date(ts);
  return Number.isNaN(d.getTime()) ? ts : d.toLocaleTimeString(locale.value);
});
const metaLine = computed(() => `${timeStr.value} iter=${node.value.iteration ?? 0}`);
const accessibleLabel = computed(() =>
  [kindLabel.value, abilitySummary.value, statusLabel.value, metaLine.value]
    .filter(Boolean)
    .join(" · "),
);
const topY = computed(() => props.layoutNode.y - CARD_HEIGHT / 2);

function onSelect(): void {
  const id = node.value.id;
  if (id) emit("select", id);
}
</script>

<template>
  <g
    class="ac-node"
    :class="[`ac-node--${cls}`, status && `ac-node--${status}`, { selected: props.selected }]"
    :style="{ '--chain-node-color': chainToken(cls) }"
    :transform="`translate(${layoutNode.x}, ${topY})`"
    tabindex="0"
    role="button"
    :aria-label="accessibleLabel"
    :aria-pressed="props.selected"
    @click.stop="onSelect"
    @keydown.enter.prevent="onSelect"
    @keydown.space.prevent="onSelect"
  >
    <title>{{ accessibleLabel }}</title>
    <rect class="ac-node-box" :width="NODE_WIDTH" :height="CARD_HEIGHT" rx="6" />
    <circle class="ac-node-dot" cx="10" cy="24" r="3.5" />
    <rect
      class="ac-node-colorbar"
      :x="NODE_WIDTH - 6"
      y="6"
      width="3"
      :height="CARD_HEIGHT - 12"
      rx="1.5"
    />
    <text class="ac-node-meta" x="20" y="20">{{ metaLine }}</text>
    <text class="ac-node-abilities" x="20" y="36">{{ caption }}</text>
    <text
      v-if="layoutNode.isHead"
      class="ac-node-badge ac-node-badge--head"
      :x="NODE_WIDTH - 16"
      y="20"
    >
      {{ t("actionChain.headBadge") }}
    </text>
    <text
      v-if="layoutNode.isBranchPoint"
      class="ac-node-badge ac-node-badge--fork"
      :x="NODE_WIDTH - 16"
      y="36"
    >
      {{ t("actionChain.forkBadge") }}
    </text>
  </g>
</template>
