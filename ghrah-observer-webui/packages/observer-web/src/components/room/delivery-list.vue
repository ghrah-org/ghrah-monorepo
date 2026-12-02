<!--
SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>

SPDX-License-Identifier: Apache-2.0
-->
<script setup lang="ts">
import type { TranscriptEntryView, TurnCardView } from "@ghrah/protocol";
import { computed, reactive, ref } from "vue";
import { useI18n } from "vue-i18n";
import UiButton from "@/components/ui/button.vue";
import ConfirmDialog from "@/components/ui/confirm-dialog.vue";
import { useObserver } from "@/composables/useObserver";
import { deliveryStateText, recipientOrder } from "./turn-card-model.js";

const props = defineProps<{
  entry: TranscriptEntryView;
  recipientId: (id: string) => string;
  recipientName: (id: string) => string;
  turns: ReadonlyMap<string, TurnCardView>;
  projectId: string;
  roomId: string;
  canOperate?: boolean;
}>();
const emit = defineEmits<{ locate: [turnId: string] }>();
const { t } = useI18n();
const { checkRoomDeliveryRetry, changeRoomDelivery } = useObserver();
const busy = reactive(new Set<string>());
const errors = reactive(new Map<string, string>());
const confirmRetry = ref<string>();
const retryCandidates = new Set(["failed", "interrupted", "parked", "cancelled"]);

const deliveries = computed(() => {
  const rank = recipientOrder(props.entry, props.recipientId);
  const unique = new Map(props.entry.deliveries.map((item) => [item.delivery_id, item]));
  return [...unique.values()]
    .map((delivery) => ({
      delivery,
      name: props.recipientName(delivery.recipient_id),
      rank: rank.get(props.recipientId(delivery.recipient_id)) ?? rank.size,
    }))
    .sort((left, right) => left.rank - right.rank);
});

async function operate(deliveryId: string, action: "cancel" | "checkRetry" | "retry") {
  if (!props.canOperate || busy.has(deliveryId)) return;
  const target = { projectId: props.projectId, roomId: props.roomId };
  const { entry_id: entryId } = props.entry;
  busy.add(deliveryId);
  errors.delete(deliveryId);
  try {
    if (action === "checkRetry") {
      if (await checkRoomDeliveryRetry(target, entryId, deliveryId))
        confirmRetry.value = deliveryId;
      else errors.set(deliveryId, t("room.delivery.notRetryable"));
    } else {
      await changeRoomDelivery(target, entryId, deliveryId, action);
    }
  } catch (error) {
    if (error instanceof Error && error.message.split(":")[0] === "delivery_not_cancelable") {
      errors.set(deliveryId, t("room.delivery.notCancelable"));
    } else {
      errors.set(deliveryId, t("room.delivery.actionFailed", { reason: String(error) }));
    }
  } finally {
    busy.delete(deliveryId);
  }
}

function retry() {
  const deliveryId = confirmRetry.value;
  confirmRetry.value = undefined;
  if (deliveryId) void operate(deliveryId, "retry");
}
</script>

<template>
  <ul class="delivery-list" :aria-label="t('room.delivery.recipients')">
    <li
      v-for="{ delivery, name } in deliveries"
      :key="delivery.delivery_id"
      class="delivery-recipient"
      :data-delivery-id="delivery.delivery_id"
    >
      <span class="delivery-name">@{{ name }}</span>
      <span class="human-state">{{ deliveryStateText(delivery, t) }}</span>
      <UiButton
        v-if="delivery.turn_id && turns.has(delivery.turn_id)"
        type="button"
        variant="ghost"
        size="xs"
        :aria-label="t('room.delivery.locateRecipient', { name })"
        @click="emit('locate', delivery.turn_id)"
      >
        {{ t("room.delivery.locate") }}
      </UiButton>
      <UiButton
        v-if="canOperate && delivery.cancelable"
        type="button"
        variant="ghost"
        size="xs"
        :disabled="busy.has(delivery.delivery_id)"
        @click="operate(delivery.delivery_id, 'cancel')"
      >
        {{ t("room.delivery.cancel") }}
      </UiButton>
      <UiButton
        v-if="canOperate && retryCandidates.has(delivery.display_state)"
        type="button"
        variant="ghost"
        size="xs"
        :disabled="busy.has(delivery.delivery_id) || confirmRetry === delivery.delivery_id"
        @click="operate(delivery.delivery_id, 'checkRetry')"
      >
        {{ t("room.delivery.checkRetry") }}
      </UiButton>
      <span v-if="errors.has(delivery.delivery_id)" class="delivery-error" role="alert">
        {{ errors.get(delivery.delivery_id) }}
      </span>
    </li>
  </ul>
  <ConfirmDialog
    v-if="confirmRetry"
    :title="t('agentEntity.retry')"
    :message="t('agentEntity.retryHint')"
    :confirm-label="t('agentEntity.retry')"
    @confirm="retry"
    @cancel="confirmRetry = undefined"
  />
</template>

<style scoped>
.delivery-list {
  list-style: none;
  margin: 0.25rem 0 0;
  padding: 0;
  color: var(--color-text-muted);
  font-size: var(--font-ui-note);
}
.delivery-recipient {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  column-gap: var(--spacing-2);
  overflow-wrap: anywhere;
}
.delivery-name {
  color: var(--color-text);
}
.delivery-error {
  color: var(--color-danger);
  flex-basis: 100%;
}
</style>
