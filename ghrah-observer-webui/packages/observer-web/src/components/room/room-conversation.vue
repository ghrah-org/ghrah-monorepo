<!--
SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>

SPDX-License-Identifier: Apache-2.0
-->
<script setup lang="ts">
import {
  isActiveTurn,
  type ChainTarget,
  pendingDeliveryActivity,
  projectExchanges,
  projectTurnActivity,
  type OptimisticChatEntry,
  useAgentsStore,
  useChatStore,
  useHitlStore,
  useRoomsStore,
  useTranscriptStore,
} from "@ghrah/observer-core";
import type { TranscriptEntryView, TurnCardView } from "@ghrah/protocol";
import { computed, nextTick, onScopeDispose, reactive, ref } from "vue";
import { useI18n } from "vue-i18n";
import UiButton from "@/components/ui/button.vue";
import UiSelect from "@/components/ui/select.vue";
import { roomAlign } from "@/composables/useRoomAlign";
import { useRoomActivityClock } from "@/composables/useRoomActivityClock";
import { useObserver } from "@/composables/useObserver";
import AgentEntry from "./agent-entry.vue";
import DeliveryList from "./delivery-list.vue";
import HumanEntry from "./human-entry.vue";
import SystemEntry from "./system-entry.vue";
import TurnCard from "./turn-card.vue";
import { firstLine, recipientOrder } from "./turn-card-model.js";
import { waitRequestFromPending, type WaitRequest } from "./wait-request.js";

const props = defineProps<{ projectId: string; roomId: string; canSend?: boolean }>();
const emit = defineEmits<{ retrySend: [clientSeq: number]; openAgent: [target: ChainTarget] }>();
const { t } = useI18n();
const transcript = useTranscriptStore();
const chat = useChatStore();
const agents = useAgentsStore();
const rooms = useRoomsStore();
const hitl = useHitlStore();
const { loadTurnDetail, loadRecoveryBranch } = useObserver();
let disposed = false;
onScopeDispose(() => {
  disposed = true;
});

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
const now = useRoomActivityClock(
  () =>
    turns.value.some(isActiveTurn) ||
    outgoing.value.some((item) => item.pending) ||
    entries.value.some((item) => item.deliveries.some(pendingDeliveryActivity)),
);
const roster = computed(() => agents.agentsForProject(props.projectId));
const canOperate = computed(
  () => !!props.canSend && rooms.activeRooms.get(props.roomId)?.project_id === props.projectId,
);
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

const turnSelection = ref("");
async function jumpToTurn(turnId: string) {
  if (!turnId) return;
  turnSelection.value = turnId;
  locateTurn(turnId);
  await nextTick();
  turnSelection.value = "";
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

function activityOf(turn: TurnCardView | undefined) {
  return turn && isActiveTurn(turn)
    ? projectTurnActivity(turn, transcript.activityOf(props, turn), now.value)
    : undefined;
}

async function openRecovery(turn: TurnCardView): Promise<boolean> {
  const { projectId, roomId } = props;
  const { recovery_branch_id: branchId, session_id: sessionId, agent_name: agentId } = turn;
  if (!branchId || !sessionId || turnsById.value.get(turn.turn_id)?.recovery_branch_id !== branchId)
    return false;
  const agentName = agents.getAgent({ projectId, agentId })?.agentName ?? recipientName(agentId);
  const target = { projectId, agentId, agentName, sessionId, branchId };
  if (
    !(await loadRecoveryBranch(target)) ||
    disposed ||
    roomId !== props.roomId ||
    projectId !== props.projectId
  )
    return false;
  if (turnsById.value.get(turn.turn_id)?.recovery_branch_id !== branchId) return false;
  emit("openAgent", target);
  return true;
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

async function loadEarlierNodes(turn: TurnCardView) {
  return loadTurnDetail(props.roomId, turn.turn_id, true);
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

interface TurnSlot {
  recipientSlot: boolean;
  agentId: string;
  turn?: TurnCardView;
  placeholder?: { agentId: string; startedAt: number; phase: "queued" | "preparing" };
}

function turnSlots(
  opened: TurnCardView[],
  anchor?: TranscriptEntryView,
  pending?: OptimisticChatEntry,
): TurnSlot[] {
  const current = new Map(opened.map((turn) => [recipientId(turn.agent_name), turn]));
  const slots = opened.map((turn): TurnSlot => {
    const agentId = recipientId(turn.agent_name);
    return {
      recipientSlot: !!anchor && current.get(agentId) === turn,
      agentId,
      turn,
    };
  });
  const recipients = new Set<string>();
  const append = (agentId: string, startedAt: number, phase: "queued" | "preparing") => {
    if (recipients.has(agentId) || current.has(agentId)) return;
    recipients.add(agentId);
    slots.push({
      recipientSlot: true,
      agentId,
      placeholder: { agentId, startedAt, phase },
    });
  };
  if (pending?.pending) {
    const targets = pending.targets?.length
      ? pending.targets
      : members.value
          .filter(({ subject_type }) => subject_type === "agent")
          .map(({ subject }) => subject);
    for (const target of targets)
      append(recipientId(target), Date.parse(pending.timestamp), "queued");
  }
  if (anchor) {
    for (const delivery of anchor.deliveries) {
      if (
        !pendingDeliveryActivity(delivery) ||
        (delivery.turn_id && turnsById.value.has(delivery.turn_id))
      )
        continue;
      append(
        recipientId(delivery.recipient_id),
        anchor.timestamp * 1000,
        delivery.display_state === "queued" || delivery.state === "pending"
          ? "queued"
          : "preparing",
      );
    }
    if (slots.length > 1) {
      const rank = recipientOrder(anchor, recipientId);
      slots.sort((a, b) => (rank.get(a.agentId) ?? rank.size) - (rank.get(b.agentId) ?? rank.size));
    }
  }
  return slots;
}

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
  const byPendingId = new Map(outgoing.value.map((item) => [`pending:${item.clientSeq}`, item]));
  const visible = groups.flatMap(({ exchange, entries, turns }) => {
    const anchor = entryById.value.get(exchange.anchorId);
    const pending = exchange.optimistic ? byPendingId.get(exchange.anchorId) : undefined;
    if (pending?.serverEntryId && entryById.value.has(pending.serverEntryId)) return [];
    const slots = turnSlots(turns, anchor, pending);
    if (!entries.length && !slots.length && !pending) return [];
    const key = exchange.optimistic
      ? exchange.anchorId
      : chat.localAnchor(props, exchange.anchorId);
    return [{ key, entries, slots, pending }];
  });
  if (withoutOpener.length) {
    const pendingIndex = visible.findIndex(({ pending }) => pending);
    visible.splice(pendingIndex < 0 ? visible.length : pendingIndex, 0, {
      key: "unanchored-turns",
      entries: [],
      slots: turnSlots(withoutOpener),
      pending: undefined,
    });
  }
  return {
    groups: visible,
    anchorIds,
    insertedEntryIds,
    openerByTurn,
    repliesByTurn,
    insertsByTurn,
  };
});

type ConversationItem =
  | { kind: "entry"; key: string; entry: TranscriptEntryView }
  | { kind: "pending"; key: string; outgoing: OptimisticChatEntry }
  | ({ kind: "turn"; key: string; seat?: string } & TurnSlot);

const items = computed<ConversationItem[]>((previous = []) => {
  const keysByTurn = new Map<string, string>();
  const placeholdersBySeat = new Map<string, string>();
  const reservedKeys = new Set<string>();
  for (const item of previous) {
    if (item.kind !== "turn") continue;
    if (item.turn && turnsById.value.has(item.turn.turn_id)) {
      keysByTurn.set(item.turn.turn_id, item.key);
      reservedKeys.add(item.key);
    } else if (!item.turn && item.seat) {
      placeholdersBySeat.set(item.seat, item.key);
    }
  }

  const rows: ConversationItem[] = [];
  for (const group of conversation.value.groups) {
    for (const entry of group.entries) {
      rows.push({ kind: "entry", key: `entry:${chat.localAnchor(props, entry.entry_id)}`, entry });
    }
    if (group.pending) {
      rows.push({ kind: "pending", key: `entry:${group.key}`, outgoing: group.pending });
    }
    for (const slot of group.slots) {
      const seat = slot.recipientSlot
        ? `slot:${JSON.stringify([group.key, slot.agentId])}`
        : undefined;
      const placeholderKey = seat ? (placeholdersBySeat.get(seat) ?? seat) : undefined;
      const availableKey =
        placeholderKey && !reservedKeys.has(placeholderKey) ? placeholderKey : undefined;
      // 补齐开场条目时，真实轮次可以移组，已渲染的卡片仍保留原 key。
      const key = slot.turn
        ? (keysByTurn.get(slot.turn.turn_id) ?? availableKey ?? `turn:${slot.turn.turn_id}`)
        : (availableKey ?? `pending-slot:${seat}`);
      rows.push({ kind: "turn", key, seat, ...slot });
    }
  }
  return rows;
});

function turnSequence(turn: TurnCardView | undefined) {
  if (!turn) return;
  return (
    conversation.value.openerByTurn.get(turn.turn_id)?.seq ??
    conversation.value.repliesByTurn.get(turn.turn_id)?.[0]?.seq
  );
}

const gapBefore = computed(() => {
  const boundary = transcript.room(props)?.historyGap;
  if (boundary == null) return;
  return (
    items.value.find((item) => {
      const seq =
        item.kind === "entry"
          ? item.entry.seq
          : item.kind === "turn"
            ? turnSequence(item.turn)
            : undefined;
      return seq !== undefined && seq >= boundary;
    })?.key ?? "end"
  );
});

const turnIndex = computed(() =>
  items.value.flatMap((item) => {
    if (item.kind !== "turn" || !item.turn) return [];
    const turn = item.turn;
    const opener = conversation.value.openerByTurn.get(turn.turn_id);
    const label = t("room.history.turnOption", {
      agent: recipientName(item.agentId),
      n: turn.turn_index,
    });
    const excerpt = firstLine(opener?.content ?? "").slice(0, 60);
    return [{ id: turn.turn_id, label: excerpt ? `${label} · ${excerpt}` : label }];
  }),
);
</script>

<template>
  <div ref="conversationRoot" class="room-conversation">
    <slot name="history" />
    <UiSelect
      v-if="turnIndex.length"
      class="room-turn-index"
      :model-value="turnSelection"
      :aria-label="t('room.history.turnIndex')"
      @update:model-value="jumpToTurn"
    >
      <option value="" disabled>{{ t("room.history.turnIndex") }}</option>
      <option v-for="{ id, label } in turnIndex" :key="id" :value="id">{{ label }}</option>
    </UiSelect>
    <template v-for="item in items" :key="item.key">
      <slot v-if="item.key === gapBefore" name="history-gap" />
      <template v-if="item.kind === 'entry'">
        <HumanEntry
          v-if="item.entry.author_type === 'human'"
          :entry="item.entry"
          :project-id="projectId"
          :align="roomAlign"
          :current-author="chat.currentAuthor"
          :targets="targetLabels(item.entry.targets)"
          :inserted="conversation.insertedEntryIds.has(item.entry.entry_id)"
        >
          <DeliveryList
            v-if="item.entry.deliveries.length"
            :entry="item.entry"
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
          v-else-if="item.entry.author_type === 'agent'"
          :entry="item.entry"
          :project-id="projectId"
          :agent-id="identity(item.entry.author).id"
          :agent-name="identity(item.entry.author).name"
          :anchor="conversation.anchorIds.has(item.entry.entry_id)"
          :targets="item.entry.deliveries.length ? undefined : targetLabels(item.entry.targets)"
        >
          <DeliveryList
            v-if="item.entry.deliveries.length"
            :entry="item.entry"
            :recipient-id="recipientId"
            :recipient-name="recipientName"
            :turns="turnsById"
            :room-id="roomId"
            :project-id="projectId"
            @locate="locateTurn"
          />
        </AgentEntry>
        <SystemEntry v-else :entry="item.entry" :project-id="projectId" />
      </template>
      <HumanEntry
        v-else-if="item.kind === 'pending'"
        :outgoing="item.outgoing"
        :project-id="projectId"
        :align="roomAlign"
        :current-author="chat.currentAuthor"
        :targets="targetLabels(item.outgoing.targets)"
      >
        <UiButton
          v-if="item.outgoing.retryableSend"
          type="button"
          variant="ghost"
          size="xs"
          :disabled="!canSend"
          @click="emit('retrySend', item.outgoing.clientSeq)"
        >
          {{ t("chat.retrySend") }}
        </UiButton>
      </HumanEntry>
      <TurnCard
        v-else
        :turn="item.turn"
        :data-history-seq="turnSequence(item.turn)"
        :placeholder="item.placeholder"
        :activity="activityOf(item.turn)"
        :can-operate="canOperate"
        :open-recovery="openRecovery"
        :now="item.turn && !isActiveTurn(item.turn) ? undefined : now"
        :room-id="roomId"
        :project-id="projectId"
        :agent-display-name="recipientName(item.agentId)"
        :opener="item.turn && conversation.openerByTurn.get(item.turn.turn_id)"
        :entries="item.turn && conversation.insertsByTurn.get(item.turn.turn_id)"
        :replies="item.turn && conversation.repliesByTurn.get(item.turn.turn_id)"
        :waits="item.turn && waitsByTurn.get(item.turn.turn_id)"
        :detail="item.turn && detailOf(item.turn)"
        :loading="item.turn && details.get(item.turn.turn_id) === 'loading'"
        :error="item.turn && details.get(item.turn.turn_id) === 'error' ? 'load' : null"
        :load-earlier-nodes="loadEarlierNodes"
        @expand="expand"
      />
    </template>
    <slot v-if="gapBefore === 'end'" name="history-gap" />
    <template v-if="!items.length">
      <p v-if="chat.hasPending({ projectId, roomId })" class="room-skeleton" role="status">
        {{ t("room.humanState.pending") }}
      </p>
      <p v-else class="room-empty">{{ t("chat.empty") }}</p>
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
.room-turn-index {
  align-self: start;
  max-inline-size: 100%;
}
.room-empty,
p.room-skeleton {
  margin: var(--spacing-3) 0;
  color: var(--color-text-muted);
  text-align: center;
}
</style>
