// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
// SPDX-License-Identifier: Apache-2.0

import { defineComponent, h, reactive, ref } from "vue";
import type { PropType } from "vue";
import { CardConfirmation, cardButton } from "./controls.ts";
import { cardLabels } from "./labels.ts";
import { deliveryStateText, recipientOrder } from "./model.ts";
import type { TranscriptEntryView } from "./types.ts";

export interface DeliveryActions {
  locate?(turnId: string): void;
  cancel?(deliveryId: string): Promise<void>;
  checkRetry?(deliveryId: string): Promise<boolean>;
  retry?(deliveryId: string): Promise<void>;
}

const retryCandidates = new Set([
  "failed",
  "interrupted",
  "parked",
  "cancelled",
]);

export const DeliveryList = defineComponent({
  props: {
    entry: { type: Object as PropType<TranscriptEntryView>, required: true },
    recipientId: {
      type: Function as PropType<(id: string) => string>,
      required: true,
    },
    recipientName: {
      type: Function as PropType<(id: string) => string>,
      required: true,
    },
    turnIds: { type: Object as PropType<ReadonlySet<string>>, required: true },
    actions: Object as PropType<DeliveryActions>,
    locale: { type: String, default: "zh-CN" },
    canOperate: Boolean,
  },
  setup(props) {
    const busy = reactive(new Set<string>());
    const errors = reactive(new Map<string, string>());
    const confirming = ref<string>();

    async function operate(
      id: string,
      action: "cancel" | "checkRetry" | "retry",
    ) {
      const run = props.actions?.[action];
      if (!props.canOperate || !run || busy.has(id)) return;
      busy.add(id);
      errors.delete(id);
      const t = cardLabels(props.locale);
      try {
        const result = await run(id);
        if (action === "checkRetry") {
          if (result) confirming.value = id;
          else errors.set(id, t("room.delivery.notRetryable"));
        }
      } catch (error) {
        const notCancelable =
          error instanceof Error &&
          error.message.split(":")[0] === "delivery_not_cancelable";
        errors.set(
          id,
          notCancelable
            ? t("room.delivery.notCancelable")
            : t("room.delivery.actionFailed", { reason: String(error) }),
        );
      } finally {
        busy.delete(id);
      }
    }

    return () => {
      const {
        actions,
        entry,
        turnIds,
        canOperate,
        recipientId,
        recipientName,
      } = props;
      const t = cardLabels(props.locale);
      const order = recipientOrder(entry, recipientId);
      const deliveries = [
        ...new Map(
          entry.deliveries.map((item) => [item.delivery_id, item]),
        ).values(),
      ].sort(
        (left, right) =>
          (order.get(recipientId(left.recipient_id)) ?? order.size) -
          (order.get(recipientId(right.recipient_id)) ?? order.size),
      );
      return [
        h(
          "ul",
          {
            class: "delivery-list",
            "aria-label": t("room.delivery.recipients"),
          },
          deliveries.map((delivery) => {
            const { delivery_id: id, turn_id: turnId } = delivery;
            const name = recipientName(delivery.recipient_id);
            return h(
              "li",
              { key: id, class: "delivery-recipient", "data-delivery-id": id },
              [
                h("span", { class: "delivery-name" }, `@${name}`),
                h(
                  "span",
                  { class: "human-state" },
                  deliveryStateText(delivery, t),
                ),
                actions?.locate &&
                  turnId &&
                  turnIds.has(turnId) &&
                  cardButton(t("room.delivery.locate"), "ghost", {
                    "aria-label": t("room.delivery.locateRecipient", { name }),
                    onClick: () => actions.locate?.(turnId),
                  }),
                canOperate &&
                  actions?.cancel &&
                  delivery.cancelable &&
                  cardButton(t("room.delivery.cancel"), "ghost", {
                    disabled: busy.has(id),
                    onClick: () => operate(id, "cancel"),
                  }),
                canOperate &&
                  actions?.checkRetry &&
                  actions.retry &&
                  retryCandidates.has(delivery.display_state) &&
                  cardButton(t("room.delivery.checkRetry"), "ghost", {
                    disabled: busy.has(id) || confirming.value !== undefined,
                    onClick: () => operate(id, "checkRetry"),
                  }),
                errors.has(id) &&
                  h(
                    "span",
                    { class: "delivery-error", role: "alert" },
                    errors.get(id),
                  ),
              ],
            );
          }),
        ),
        confirming.value &&
          h(CardConfirmation, {
            title: t("retry"),
            message: t("retryHint"),
            label: t("retry"),
            cancel: t("cancel"),
            onCancel: () => {
              confirming.value = undefined;
            },
            onConfirm: () => {
              const id = confirming.value;
              confirming.value = undefined;
              if (id) void operate(id, "retry");
            },
          }),
      ];
    };
  },
});
