<!--
SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>

SPDX-License-Identifier: Apache-2.0
-->
<script setup lang="ts">
import {
  projectExchanges,
  useAgentsStore,
  useChatStore,
  useHitlStore,
  useRoomsStore,
  useTranscriptStore,
} from "@ghrah/observer-core";
import type { TranscriptEntryView, TurnCardView } from "@ghrah/protocol";
import { computed, reactive, ref } from "vue";
import { useI18n } from "vue-i18n";
import UiButton from "@/components/ui/button.vue";
import { roomAlign } from "@/composables/useRoomAlign";
import { useObserver } from "@/composables/useObserver";
import AgentEntry from "./agent-entry.vue";
import DeliveryList from "./delivery-list.vue";
import HumanEntry from "./human-entry.vue";
import SystemEntry from "./system-entry.vue";
import TurnCard from "./turn-card.vue";
import { recipientOrder } from "./turn-card-model.js";
import { waitRequestFromPending, type WaitRequest } from "./wait-request.js";

const props = defineProps<{ projectId: string; roomId: string; canSend?: boolean }>();
const emit = defineEmits<{ retrySend: [clientSeq: number] }>();
const { t } = useI18n();
const transcript = useTranscriptStore();
const chat = useChatStore();
const agents = useAgentsStore();
const rooms = useRoomsStore();
const hitl = useHitlStore();
const { loadTurnDetail } = useObserver();

const entries = computed(() => transcript.entriesOf(props));
const turns = computed(() => transcript.turnsOf(props));
const turnsById = computed(() => new Map(turns.value.map((turn) => [turn.turn_id, turn])));
const conversationRoot = ref<HTMLElement | null>(null);
const outgoing = computed(() =>
  chat.entries.filter(
    (entry) => entry.projectId === props.projectId && entry.roomId === props.roomId,
  ),
);
const members = computed(() => rooms.rooms.get(props.roomId)?.members ?? []);
const roster = computed(() => agents.agentsForProject(props.projectId));
const agentIds = computed(
  () =>
    new Set(
      members.value
        .filter(({ subject_type }) => subject_type === "agent")
        .flatMap(({ subject, subject_name }) =>
          subject_name ? [subject, subject_name] : [subject],
        ),
    ),
);

function identity(value: string) {
  const member =
    members.value.find((m) => m.subject === value) ??
    members.value.find((m) => m.subject_name === value);
  const agent =
    roster.value.find((a) => a.agentId === (member?.subject ?? value)) ??
    roster.value.find((a) => a.agentName === value);
  return {
    id: agent?.agentId ?? member?.subject ?? value,
    name: member?.subject_name || agent?.agentName || value,
  };
}
function targetLabels(ids: readonly string[] | undefined) {
  return ids?.map((id) => identity(id).name) ?? [];
}

function recipientId(value: string): string {
  return identity(value).id;
}

function recipientName(value: string): string {
  return identity(value).name;
}

function locateTurn(turnId: string): void {
  const card = conversationRoot.value?.querySelector(`[data-turn-id="${CSS.escape(turnId)}"]`);
  card?.querySelector<HTMLElement>(".tc-toggle")?.focus({ preventScroll: true });
  card?.scrollIntoView({ block: "nearest" });
}

const entryById = computed(() => new Map(entries.value.map((entry) => [entry.entry_id, entry])));
const details = reactive(new Map<string, "loading" | "error">());
function detailOf(turn: TurnCardView) {
  return transcript.turnDetail({
    projectId: props.projectId,
    agentId: turn.agent_name,
    turnId: turn.turn_id,
  });
}

async function expand(turn: TurnCardView) {
  const { roomId } = props;
  const id = turn.turn_id;
  const cached = detailOf(turn);
  const stale = cached !== undefined && cached.nodes.length === 0 && turn.stats.node_count > 0;
  if ((cached && !stale) || details.get(id) === "loading") return;
  details.set(id, "loading");
  try {
    await loadTurnDetail(roomId, id);
    if (detailOf(turn)) details.delete(id);
    else details.set(id, "error");
  } catch {
    details.set(id, "error");
  }
}

const waitsByTurn = computed(() => {
  const map = new Map<string, WaitRequest[]>();
  for (const request of hitl.pendingRequests) {
    if (request.projectId !== props.projectId) continue;
    const wait = waitRequestFromPending(request);
    if (!wait) continue;
    const group = map.get(wait.turnId) ?? [];
    group.push(wait);
    map.set(wait.turnId, group);
  }
  return map;
});

const conversation = computed(() => {
  const history = projectExchanges(entries.value, turns.value, outgoing.value, agentIds.value);
  const anchorIds = new Set(history.map(({ anchorId }) => anchorId));
  const groups = history.map((exchange) => ({
    exchange,
    entries: [] as TranscriptEntryView[],
    turns: [] as TurnCardView[],
  }));
  const groupByEntry = new Map(
    groups.flatMap((group) => group.exchange.entryIds.map((id) => [id, group] as const)),
  );
  const groupByTurn = new Map(
    groups.flatMap((group) => group.exchange.turnIds.map((id) => [id, group] as const)),
  );
  const openerByTurn = new Map<string, TranscriptEntryView>();
  const repliesByTurn = new Map<string, TranscriptEntryView[]>();
  const insertsByTurn = new Map<string, TranscriptEntryView[]>();
  const insertedEntryIds = new Set<string>();
  const withoutOpener: TurnCardView[] = [];
  const ordered = [...turns.value].sort(
    (a, b) =>
      a.opened_at.localeCompare(b.opened_at) ||
      a.turn_index - b.turn_index ||
      a.turn_id.localeCompare(b.turn_id),
  );
  for (const turn of ordered) {
    const group = groupByTurn.get(turn.turn_id);
    if (!group) {
      withoutOpener.push(turn);
      continue;
    }
    group.turns.push(turn);
    const opener = entryById.value.get(group.exchange.anchorId);
    if (opener) openerByTurn.set(turn.turn_id, opener);
  }
  for (const entry of entries.value) {
    const group = groupByEntry.get(entry.entry_id);
    const id = entry.turn_id;
    if (
      id &&
      turnsById.value.has(id) &&
      entry.author_type === "agent" &&
      !anchorIds.has(entry.entry_id)
    ) {
      const replies = repliesByTurn.get(id) ?? [];
      replies.push(entry);
      repliesByTurn.set(id, replies);
      continue;
    }
    const targets = new Set<string>();
    if (entry.author_type === "human") {
      if (!entry.deliveries.length && entry.insert_before_turn_id)
        targets.add(entry.insert_before_turn_id);
      for (const delivery of entry.deliveries) {
        if (!delivery.turn_id || delivery.delivery_policy !== "inject") continue;
        const turn = turnsById.value.get(delivery.turn_id);
        if (
          turn &&
          (turn.opener_delivery_id === delivery.delivery_id ||
            turn.opener_entry_id === entry.entry_id ||
            (entry.message_id && turn.opener_message_id === entry.message_id))
        )
          continue;
        if (
          turn ||
          delivery.injection_step !== null ||
          ["injected", "consumed"].includes(delivery.display_state)
        )
          targets.add(delivery.turn_id);
      }
      if (targets.size) insertedEntryIds.add(entry.entry_id);
      for (const target of targets) {
        const inserts = insertsByTurn.get(target) ?? [];
        inserts.push(entry);
        insertsByTurn.set(target, inserts);
      }
    }
    // 投递给多个目标的消息只显示一次。若它也开启了新轮，保留该轮的锚点。
    const isIndependent = entry.deliveries.some(({ turn_id }) => !turn_id || !targets.has(turn_id));
    const insertGroup =
      group?.turns.length || isIndependent
        ? undefined
        : [...targets].map((id) => groupByTurn.get(id)).find(Boolean);
    (insertGroup ?? group)?.entries.push(entry);
  }
  for (const { exchange, turns } of groups) {
    const opener = entryById.value.get(exchange.anchorId);
    if (!opener || turns.length < 2) continue;
    const rank = recipientOrder(opener, recipientId);
    const turnRank = new Map(
      turns.map((turn) => [turn.turn_id, rank.get(recipientId(turn.agent_name)) ?? rank.size]),
    );
    turns.sort(
      (left, right) =>
        (turnRank.get(left.turn_id) ?? rank.size) - (turnRank.get(right.turn_id) ?? rank.size),
    );
  }
  const visible = groups
    .filter(({ entries, turns }) => entries.length || turns.length)
    .map(({ exchange, entries, turns }) => ({ key: exchange.anchorId, entries, turns }));
  if (withoutOpener.length)
    visible.push({ key: "unanchored-turns", entries: [], turns: withoutOpener });
  const byPendingId = new Map(outgoing.value.map((item) => [`pending:${item.clientSeq}`, item]));
  return {
    groups: visible,
    anchorIds,
    insertedEntryIds,
    openerByTurn,
    repliesByTurn,
    insertsByTurn,
    pending: history.flatMap(({ anchorId, optimistic }) => {
      const item = optimistic ? byPendingId.get(anchorId) : undefined;
      return item ? [item] : [];
    }),
  };
});
</script>

<template>
  <div ref="conversationRoot" class="room-conversation">
    <template v-for="group in conversation.groups" :key="group.key">
      <template v-for="entry in group.entries" :key="entry.entry_id">
        <HumanEntry
          v-if="entry.author_type === 'human'"
          :entry="entry"
          :project-id="projectId"
          :align="roomAlign"
          :current-author="chat.currentAuthor"
          :targets="targetLabels(entry.targets)"
          :inserted="conversation.insertedEntryIds.has(entry.entry_id)"
        >
          <DeliveryList
            v-if="entry.deliveries.length"
            :entry="entry"
            :recipient-id="recipientId"
            :recipient-name="recipientName"
            :turns="turnsById"
            :room-id="roomId"
            :project-id="projectId"
            :can-operate="canSend"
            @locate="locateTurn"
          />
        </HumanEntry>
        <AgentEntry
          v-else-if="entry.author_type === 'agent'"
          :entry="entry"
          :project-id="projectId"
          :agent-id="identity(entry.author).id"
          :agent-name="identity(entry.author).name"
          :anchor="conversation.anchorIds.has(entry.entry_id)"
          :targets="entry.deliveries.length ? undefined : targetLabels(entry.targets)"
        >
          <DeliveryList
            v-if="entry.deliveries.length"
            :entry="entry"
            :recipient-id="recipientId"
            :recipient-name="recipientName"
            :turns="turnsById"
            :room-id="roomId"
            :project-id="projectId"
            @locate="locateTurn"
          />
        </AgentEntry>
        <SystemEntry v-else :entry="entry" :project-id="projectId" />
      </template>
      <TurnCard
        v-for="turn in group.turns"
        :key="turn.turn_id"
        :turn="turn"
        :room-id="roomId"
        :project-id="projectId"
        :agent-display-name="identity(turn.agent_name).name"
        :opener="conversation.openerByTurn.get(turn.turn_id)"
        :entries="conversation.insertsByTurn.get(turn.turn_id)"
        :replies="conversation.repliesByTurn.get(turn.turn_id)"
        :waits="waitsByTurn.get(turn.turn_id)"
        :detail="detailOf(turn)"
        :loading="details.get(turn.turn_id) === 'loading'"
        :error="details.get(turn.turn_id) === 'error' ? 'load' : null"
        @expand="expand"
      />
    </template>
    <HumanEntry
      v-for="item in conversation.pending"
      :key="item.clientSeq"
      :outgoing="item"
      :project-id="projectId"
      :align="roomAlign"
      :current-author="chat.currentAuthor"
      :targets="targetLabels(item.targets)"
    >
      <UiButton
        v-if="item.retryableSend"
        type="button"
        variant="ghost"
        size="xs"
        :disabled="!canSend"
        @click="emit('retrySend', item.clientSeq)"
      >
        {{ t("chat.retrySend") }}
      </UiButton>
    </HumanEntry>
    <template v-if="!conversation.groups.length">
      <p v-if="chat.hasPending({ projectId, roomId })" class="room-skeleton" role="status">
        {{ t("room.humanState.pending") }}
      </p>
      <p v-else-if="!conversation.pending.length" class="room-empty">{{ t("chat.empty") }}</p>
    </template>
  </div>
</template>

<style scoped>
.room-conversation {
  display: flex;
  flex-direction: column;
  gap: var(--spacing-2);
  min-width: 0;
}
.room-empty,
.room-skeleton {
  margin: var(--spacing-3) 0;
  color: var(--color-text-muted);
  text-align: center;
}
</style>
