<!--
SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>

SPDX-License-Identifier: Apache-2.0
-->
<script setup lang="ts">
import {
  contentBlocksFromData,
  isActiveTurn,
  withTextContent,
  type RoomActivity,
} from "@ghrah/observer-core";
import type {
  TranscriptEntryView,
  TurnCardView,
  TurnDetailView,
  TurnNodesPage,
} from "@ghrah/protocol";
import { computed, nextTick, ref, useId, watch } from "vue";
import { useI18n } from "vue-i18n";

import ActivityHeader from "./activity-header.vue";
import TurnAbortControl from "./turn-abort-control.vue";
import EntryContent from "./entry-content.vue";
import InsertNote from "./insert-note.vue";
import NodeRow from "./node-row.vue";
import WaitRow from "./wait-row.vue";
import type { WaitRequest } from "./wait-request.js";
import StatsBar from "./stats-bar.vue";
import UiButton from "@/components/ui/button.vue";
import { compactMetrics, isCompactNode } from "../action-chain/compact-node.js";
import {
  agentColorIndex,
  derivePhase,
  firstLine,
  injectedSummary,
  nodeSummary,
  triggerText,
  turnStats,
  type Phase,
} from "./turn-card-model.js";

const props = defineProps<{
  roomId: string;
  projectId?: string;
  turn?: TurnCardView;
  placeholder?: { agentId: string; startedAt: number; phase: "queued" | "preparing" };
  activity?: RoomActivity;
  now?: number;
  agentDisplayName?: string;
  opener?: TranscriptEntryView | null;
  replies?: readonly TranscriptEntryView[];
  waits?: readonly WaitRequest[];
  entries?: readonly TranscriptEntryView[];
  detail?: TurnDetailView & Partial<Pick<TurnNodesPage, "steps_before" | "next_before_node_id">>;
  loadEarlierNodes?: (turn: TurnCardView) => Promise<void>;
  loading?: boolean;
  error?: string | null;
  canOperate?: boolean;
  openRecovery?: (turn: TurnCardView) => Promise<boolean>;
}>();
const emit = defineEmits<{ expand: [turn: TurnCardView] }>();
const { t, locale } = useI18n();
const titleId = useId();

const detail = computed(() => {
  const view = props.detail;
  if (
    view &&
    props.turn &&
    view.turn.turn_id === props.turn.turn_id &&
    view.turn.agent_name === props.turn.agent_name
  ) {
    return view;
  }
  return undefined;
});
const nodes = computed(() => detail.value?.nodes ?? []);
// 空缓存只可能是轮次刚打开时的 0 节点快照；轮次已有节点时应重新拉取。
const needsDetail = computed(
  () => !detail.value || (nodes.value.length === 0 && (props.turn?.stats.node_count ?? 0) > 0),
);
const compactNode = computed(() => {
  const [first] = nodes.value;
  return nodes.value.length === 1 &&
    !detail.value?.next_before_node_id &&
    first &&
    isCompactNode(first)
    ? first
    : undefined;
});
const compact = computed(() => (compactNode.value ? compactMetrics(compactNode.value) : null));
const now = computed(() => props.now ?? Date.now());
const live = computed<RoomActivity | undefined>(
  () => props.activity ?? (props.placeholder ? { ...props.placeholder, steps: 0 } : undefined),
);
const finalReply = computed(
  () =>
    props.turn?.status === "open" &&
    props.replies?.find(
      (entry) =>
        entry.ability === "end_task" ||
        (entry.ability === "conversation" &&
          live.value?.responseAt !== undefined &&
          live.value.responseAt >= entry.timestamp * 1000),
    ),
);
const recoveryBusy = ref(false);
const recoveryFailed = ref(false);

async function viewRecovery() {
  if (!props.openRecovery || !props.turn?.recovery_branch_id || recoveryBusy.value) return;
  recoveryBusy.value = true;
  recoveryFailed.value = false;
  try {
    recoveryFailed.value = !(await props.openRecovery(props.turn));
  } catch {
    recoveryFailed.value = true;
  } finally {
    recoveryBusy.value = false;
  }
}
const last = computed(() => {
  const metrics = compact.value;
  if (metrics && metrics.tokensBefore !== null && metrics.tokensAfter !== null) {
    return t("room.card.compactTokens", {
      before: metrics.tokensBefore,
      after: metrics.tokensAfter,
    });
  }
  return (
    firstLine(props.replies?.at(-1)?.content ?? "") ||
    (props.turn?.status === "open" && live.value?.preview) ||
    nodeSummary(nodes.value.at(-1))
  );
});

const agentId = computed(() => props.turn?.agent_name ?? props.placeholder?.agentId ?? "");
const agentName = computed(() => props.agentDisplayName?.trim() || agentId.value);
const initial = computed(() => Array.from(agentName.value)[0]?.toLocaleUpperCase(locale.value));
const agentColor = computed(
  () => `var(--agent-a${agentColorIndex(agentId.value)}, var(--color-text-muted))`,
);
const trigger = computed(() =>
  props.turn ? triggerText(props.turn, props.opener ?? null, t) : "",
);
const phase = computed<Phase>(() => {
  const durable = props.turn
    ? derivePhase(props.turn, nodes.value, now.value)
    : ({ kind: "idle" } as const);
  if (finalReply.value) return { kind: "done" };
  if (
    live.value &&
    (durable.kind === "idle" ||
      (durable.kind === "acting" && live.value.lastSignalAt !== undefined))
  ) {
    return { kind: live.value.phase };
  }
  return durable;
});
const stats = computed(() =>
  props.turn ? turnStats(props.turn, nodes.value, now.value) : undefined,
);
const duration = computed(() => {
  if (finalReply.value && live.value) {
    const elapsed = finalReply.value.timestamp * 1000 - live.value.startedAt;
    return Number.isFinite(elapsed) ? Math.max(0, elapsed) : null;
  }
  if (stats.value) return stats.value.durationMs;
  return live.value && Number.isFinite(live.value.startedAt)
    ? Math.max(0, now.value - live.value.startedAt)
    : null;
});
const inserted = computed(() => injectedSummary(props.entries ?? [], props.turn?.turn_id ?? ""));
const waits = computed(() =>
  props.turn && isActiveTurn(props.turn)
    ? (props.waits?.filter(
        (request) =>
          request.turnId === props.turn?.turn_id &&
          request.agentId === agentId.value &&
          request.status === "pending",
      ) ?? [])
    : [],
);
const replies = computed(
  () =>
    props.replies?.map((entry) => ({
      entry,
      blocks: withTextContent(contentBlocksFromData(entry), entry.content),
    })) ?? [],
);
const earlierSteps = computed(() => detail.value?.steps_before ?? 0);
const earlierCursor = computed(() => detail.value?.next_before_node_id);
const earlierLoading = ref(false);
const earlierFailed = ref(false);
const timelineRoot = ref<HTMLElement | null>(null);

async function loadEarlier(event: MouseEvent) {
  const { turn, loadEarlierNodes } = props;
  const startCursor = earlierCursor.value;
  if (!turn || !loadEarlierNodes || !startCursor || earlierLoading.value) return;
  const button = event.currentTarget as HTMLElement;
  const container = button.closest<HTMLElement>("[data-room-scroll]");
  const top = container?.getBoundingClientRect().top;
  const anchor = [
    ...(timelineRoot.value?.querySelectorAll<HTMLElement>("[data-turn-node]") ?? []),
  ].find((row) => top === undefined || row.getBoundingClientRect().bottom > top);
  const offset = anchor?.getBoundingClientRect().top;
  const hadFocus = document.activeElement === button;
  earlierLoading.value = true;
  earlierFailed.value = false;
  try {
    await loadEarlierNodes(turn);
    earlierFailed.value = earlierCursor.value === startCursor;
  } catch {
    earlierFailed.value = true;
  } finally {
    earlierLoading.value = false;
  }
  await nextTick();
  if (container && anchor?.isConnected && offset !== undefined) {
    container.scrollTop += anchor.getBoundingClientRect().top - offset;
  }
  if (hadFocus && !button.isConnected && document.activeElement === document.body) {
    anchor?.focus({ preventScroll: true });
  }
}
const timeline = computed(() => {
  const byStep = new Map<number, typeof inserted.value.inlineInserts>();
  for (const item of inserted.value.inlineInserts) {
    if (item.step <= earlierSteps.value) continue;
    const atStep = byStep.get(item.step) ?? [];
    atStep.push(item);
    byStep.set(item.step, atStep);
  }
  let step = earlierSteps.value;
  const rows = nodes.value.map((node) => {
    if (node.metadata.node_kind === "compact" || node.metadata.node_kind === "incomplete")
      return { node, inserts: [] };
    const inserts = byStep.get(++step) ?? [];
    byStep.delete(step);
    return { node, inserts };
  });
  return { rows, remaining: [...byStep.values()].flat() };
});

const bodyId = computed(() => (props.turn ? `tc-body-${props.turn.turn_id}` : ""));
const storageKey = computed(() =>
  props.turn ? `tc-expanded:${props.roomId}:${props.turn.turn_id}` : "",
);
const remembered = ref<boolean | null>(null);
const expanded = computed(() => remembered.value ?? props.turn?.status === "waiting_hitl");

watch(
  storageKey,
  (key) => {
    remembered.value = null;
    if (!key) return;
    try {
      const stored = globalThis.sessionStorage?.getItem(key);
      if (stored === "true" || stored === "false") remembered.value = stored === "true";
    } catch {
      // 浏览器限制存储时，仍允许在当前卡片上展开。
    }
  },
  { immediate: true },
);

watch(
  [storageKey, expanded],
  ([, open]) => {
    if (props.turn && open && needsDetail.value && !props.loading) emit("expand", props.turn);
  },
  { immediate: true },
);

function toggle() {
  remembered.value = !expanded.value;
  try {
    globalThis.sessionStorage?.setItem(storageKey.value, String(remembered.value));
  } catch {
    // 当前卡片保留用户选择。
  }
}
</script>

<template>
  <article
    class="turn-card room-message-row"
    data-room-item
    :class="{ 'turn-card--compact': compactNode, 'room-skeleton': !turn }"
    :data-turn-id="turn?.turn_id"
    :data-status="turn?.status ?? placeholder?.phase"
    :data-expanded="expanded"
    :style="{ '--room-avatar-ring': agentColor }"
    :aria-labelledby="titleId"
  >
    <div class="tc-rail" aria-hidden="true">
      <span class="tc-avatar room-message-avatar">{{ initial }}</span>
    </div>
    <div class="tc-main">
      <ActivityHeader
        :title-id="titleId"
        :opened-at="turn?.opened_at ?? placeholder?.startedAt"
        :can-expand="!!turn"
        :phase="phase"
        :trigger="trigger"
        :agent-name="agentName"
        :compact="compact"
        :expanded="expanded"
        :body-id="bodyId"
        :duration-ms="duration"
        :signal-age-ms="
          phase.kind === 'stale' && live?.lastSignalAt !== undefined
            ? Math.max(0, now - live.lastSignalAt)
            : undefined
        "
        :steps="!finalReply && turn?.status === 'open' ? live?.steps : undefined"
        :ability="
          phase.kind === 'recent_step' || phase.kind === 'drafting' ? live?.ability : undefined
        "
        @toggle="toggle"
      >
        <template #actions>
          <TurnAbortControl
            v-if="projectId && turn"
            :key="turn.turn_id"
            :room="{ projectId, roomId }"
            :turn="turn"
            :agent-name="agentName"
            :can-abort="isActiveTurn(turn) && !finalReply"
            :can-operate="!!canOperate"
          />
        </template>
      </ActivityHeader>
      <p v-if="inserted.injected || inserted.waiting" class="tc-injected">
        {{ t("room.card.injected", { injected: inserted.injected, waiting: inserted.waiting }) }}
      </p>
      <p v-if="!expanded && last" class="tc-last">{{ last }}</p>
      <section
        v-if="turn"
        :id="bodyId"
        class="tc-body"
        :hidden="!expanded"
        :aria-hidden="!expanded"
      >
        <template v-if="expanded">
          <div v-if="earlierCursor && loadEarlierNodes" class="tc-earlier">
            <UiButton
              type="button"
              variant="ghost"
              size="xs"
              :aria-busy="earlierLoading"
              :aria-disabled="earlierLoading"
              @click="loadEarlier"
            >
              {{
                earlierLoading
                  ? t("room.card.loading")
                  : earlierSteps
                    ? t("room.card.earlierSteps", { n: earlierSteps })
                    : t("room.card.earlierNodes")
              }}
            </UiButton>
            <p v-if="earlierFailed" class="tc-error" role="alert">
              {{ t("room.card.loadFailed") }}
            </p>
          </div>
          <div v-if="loading || (!detail && !error)" class="tc-skeleton" role="status">
            {{ t("room.card.loading") }}
          </div>
          <div
            v-else-if="error && (!detail || (nodes.length === 0 && turn.stats.node_count > 0))"
            class="tc-error"
          >
            <p role="alert">{{ t("room.card.loadFailed") }}</p>
            <UiButton variant="secondary" size="xs" type="button" @click="emit('expand', turn)">
              {{ t("room.card.retry") }}
            </UiButton>
          </div>
          <div v-else-if="nodes.length === 0 && turn.stats.node_count === 0" class="tc-empty">
            {{ t("room.card.emptyNodes") }}
          </div>
          <div v-else-if="nodes.length === 0" class="tc-skeleton" role="status">
            {{ t("room.card.loading") }}
          </div>
          <div v-else ref="timelineRoot" class="tc-timeline">
            <template v-for="{ node, inserts } in timeline.rows" :key="node.id">
              <NodeRow
                :node="node"
                :project-id="projectId ?? ''"
                :data-turn-node="node.id"
                tabindex="-1"
              />
              <InsertNote
                v-for="{ entry, step } in inserts"
                :key="entry.entry_id"
                :entry="entry"
                :step="step"
              />
            </template>
          </div>
          <InsertNote
            v-for="{ entry, step } in timeline.remaining"
            :key="entry.entry_id"
            :entry="entry"
            :step="step"
          />
          <EntryContent
            v-for="{ entry, blocks } in replies"
            :key="entry.entry_id"
            class="tc-reply"
            :data-ability="entry.ability"
            :content="entry.content"
            :blocks="blocks"
            :project-id="projectId ?? ''"
          />
          <div v-if="inserted.waitingInserts.length" class="insert-waiting">
            {{ t("room.insert.waiting") }}
            <InsertNote
              v-for="entry in inserted.waitingInserts"
              :key="entry.entry_id"
              :entry="entry"
            />
          </div>
          <div v-if="waits.length || $slots.waits" class="tc-wait-list">
            <WaitRow v-for="request in waits" :key="request.requestId" :request="request" />
            <slot name="waits" />
          </div>
        </template>
      </section>
      <p v-if="turn?.recovery_branch_id" class="tc-recovery">
        {{ t("room.card.recovery") }} <code>{{ turn.recovery_branch_id }}</code>
        <UiButton
          v-if="openRecovery"
          type="button"
          variant="ghost"
          size="xs"
          :disabled="recoveryBusy"
          @click="viewRecovery"
        >
          {{ t("room.abort.openRecovery") }}
        </UiButton>
        <span v-if="recoveryFailed" class="tc-error" role="alert">{{
          t("room.abort.recoveryUnavailable")
        }}</span>
      </p>
      <StatsBar
        v-if="expanded && turn && stats && turn.status !== 'open'"
        :stats="stats"
        :turn-index="turn.turn_index"
      />
    </div>
  </article>
</template>

<style scoped>
.turn-card {
  border-radius: var(--radius-lg);
}

.turn-card[data-expanded="true"] {
  background: var(--row-tint-expanded, transparent);
}

@media (hover: hover) {
  .turn-card:hover {
    background: var(--row-tint-hover, transparent);
  }
}

.tc-last,
.tc-injected {
  margin: 0;
  color: var(--color-text-muted);
  font-size: var(--font-ui-note);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.tc-body:not([hidden]) {
  overflow-wrap: anywhere;
  padding-block: var(--spacing-2);
}

.tc-timeline {
  display: grid;
  gap: 0.375rem;
}

.tc-skeleton,
.tc-empty,
.tc-recovery,
.insert-waiting {
  color: var(--color-text-muted);
  font-size: var(--font-ui-note);
}

.tc-error {
  color: var(--color-danger);
}

.tc-reply {
  margin-block: var(--spacing-2);
}

.tc-recovery {
  padding-inline-start: var(--spacing-2);
  border-inline-start: 2px solid var(--color-selected-line);
  overflow-wrap: anywhere;
}
</style>
