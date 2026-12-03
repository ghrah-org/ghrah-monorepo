<!--
SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>

SPDX-License-Identifier: Apache-2.0
-->
<script setup lang="ts">
import type { RoomTarget } from "@ghrah/observer-core";
import { TurnAbortViewSchema, type TurnCardView } from "@ghrah/protocol";
import { computed, ref } from "vue";
import { useI18n } from "vue-i18n";
import UiButton from "@/components/ui/button.vue";
import ConfirmDialog from "@/components/ui/confirm-dialog.vue";
import { useObserver } from "@/composables/useObserver";

const props = defineProps<{
  room: RoomTarget;
  turn: TurnCardView;
  agentName: string;
  canAbort: boolean;
  canOperate: boolean;
}>();
const { t } = useI18n();
const { turnAbort, refreshRoom } = useObserver();
const confirming = ref(false);
const busy = ref(false);
const failure = ref("");
const notice = ref("");
const validTarget = computed(
  () =>
    !!props.room.projectId &&
    !!props.room.roomId &&
    !!props.turn.agent_name &&
    !!props.turn.session_id &&
    !!props.turn.turn_id,
);

function requestConfirmation() {
  if (!props.canAbort || !props.canOperate || !validTarget.value || busy.value) return;
  failure.value = "";
  notice.value = "";
  confirming.value = true;
}

async function confirmAbort() {
  if (!confirming.value || busy.value) return;
  confirming.value = false;
  if (!props.canAbort) {
    notice.value = t("room.abort.alreadyEnded");
    return;
  }
  if (!props.canOperate || !validTarget.value) {
    failure.value = t("room.abort.unavailable");
    return;
  }
  const { projectId, roomId } = props.room;
  const { turn_id: turnId, session_id: sessionId, agent_name: agentId } = props.turn;
  busy.value = true;
  try {
    const result = await turnAbort(
      { projectId, agentId, agentName: props.agentName },
      { turnId, sessionId },
    );
    if (!result) {
      failure.value = t("room.abort.unconfirmed");
    } else if (!result.success) {
      switch (result.error) {
        case "turn_not_found":
          failure.value = t("room.abort.notFound");
          break;
        case "agent_offline":
          failure.value = t("room.abort.offline");
          break;
        default:
          failure.value = t("room.abort.failed", {
            reason: result.error ?? t("room.abort.unknown"),
          });
      }
    } else {
      const receipt = TurnAbortViewSchema.safeParse(result.data);
      if (!receipt.success || receipt.data.turn_id !== turnId) {
        failure.value = t("room.abort.unconfirmed");
      } else if (receipt.data.already_terminal) {
        notice.value = t("room.abort.alreadyEnded");
      } else if (receipt.data.result_pending) {
        notice.value = t("room.abort.resultPending");
      }
    }
  } catch {
    failure.value = t("room.abort.unconfirmed");
  } finally {
    try {
      await refreshRoom({ projectId, roomId }, turnId);
    } catch {
      if (!failure.value) failure.value = t("room.abort.refreshFailed");
    } finally {
      busy.value = false;
    }
  }
}
</script>

<template>
  <UiButton
    v-if="(canAbort && validTarget) || busy"
    class="tc-abort-button"
    type="button"
    variant="ghost"
    size="xs"
    :disabled="!canOperate || busy"
    :aria-busy="busy"
    @click="requestConfirmation"
  >
    {{ t("room.abort.action") }}
  </UiButton>
  <span v-if="failure" class="tc-abort-error" role="alert">{{ failure }}</span>
  <span v-if="notice" class="tc-abort-notice" role="status">{{ notice }}</span>
  <ConfirmDialog
    v-if="confirming"
    :title="t('room.abort.title')"
    :message="t('room.abort.confirm', { agent: agentName })"
    :confirm-label="t('room.abort.action')"
    danger
    @cancel="confirming = false"
    @confirm="confirmAbort"
  />
</template>

<style scoped>
.tc-abort-error,
.tc-abort-notice {
  font-size: var(--font-ui-note);
}
.tc-abort-error {
  color: var(--color-danger);
}
.tc-abort-notice {
  color: var(--color-text-muted);
}
</style>
