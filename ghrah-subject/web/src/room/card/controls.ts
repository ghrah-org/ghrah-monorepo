// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
// SPDX-License-Identifier: Apache-2.0

import {
  defineComponent,
  h,
  onBeforeUnmount,
  onMounted,
  ref,
  useId,
} from "vue";
import type { PropType, VNode } from "vue";
import { firstLine } from "./model.ts";
import type { Translate } from "./model.ts";
import type { RoomCardActions, TurnCardView, WaitRequest } from "./types.ts";

type Attributes = Readonly<Record<string, unknown>>;

export function cardButton(
  label: string | VNode,
  variant: "ghost" | "primary" | "secondary" | "danger",
  attrs: Attributes,
  small = true,
) {
  return h(
    "button",
    {
      ...attrs,
      type: "button",
      class: [
        "ui-button",
        `ui-button-${variant}`,
        `btn-${variant}`,
        small && "btn-xs",
        attrs.class,
      ],
    },
    label,
  );
}

export const CardConfirmation = defineComponent({
  props: {
    title: { type: String, required: true },
    message: { type: String, required: true },
    label: { type: String, required: true },
    cancel: { type: String, required: true },
    danger: Boolean,
  },
  emits: ["confirm", "cancel"],
  setup(props, { emit }) {
    const dialog = ref<HTMLDialogElement>();
    const titleId = useId();
    const messageId = useId();
    onMounted(() => dialog.value?.showModal());
    onBeforeUnmount(() => dialog.value?.close());
    function finish(action: "confirm" | "cancel") {
      dialog.value?.close();
      emit(action);
    }
    return () =>
      h(
        "dialog",
        {
          ref: dialog,
          class: "room-card-dialog",
          "aria-labelledby": titleId,
          "aria-describedby": messageId,
          onCancel: (event: Event) => {
            event.preventDefault();
            finish("cancel");
          },
          onClick: (event: MouseEvent) => {
            if (event.target !== dialog.value || !dialog.value) return;
            const { left, right, top, bottom } =
              dialog.value.getBoundingClientRect();
            if (
              event.clientX < left ||
              event.clientX > right ||
              event.clientY < top ||
              event.clientY > bottom
            ) {
              finish("cancel");
            }
          },
        },
        [
          h("header", [h("h2", { id: titleId }, props.title)]),
          h("p", { id: messageId }, props.message),
          h("footer", [
            cardButton(
              props.cancel,
              "secondary",
              { autofocus: true, onClick: () => finish("cancel") },
              false,
            ),
            cardButton(
              props.label,
              props.danger ? "danger" : "primary",
              { onClick: () => finish("confirm") },
              false,
            ),
          ]),
        ],
      );
  },
});

type TurnActions = Pick<RoomCardActions, "abort" | "refresh">;

export const AbortControl = defineComponent({
  props: {
    turn: { type: Object as PropType<TurnCardView>, required: true },
    name: { type: String, required: true },
    active: Boolean,
    allowed: Boolean,
    actions: { type: Object as PropType<TurnActions>, required: true },
    t: { type: Function as PropType<Translate>, required: true },
  },
  setup(props) {
    const confirming = ref(false);
    const busy = ref(false);
    const failure = ref("");
    const notice = ref("");
    const trigger = ref<HTMLButtonElement>();
    const valid = () =>
      Boolean(
        props.turn.turn_id && props.turn.agent_name && props.turn.session_id,
      );
    function dismiss() {
      confirming.value = false;
      trigger.value?.focus();
    }
    async function confirm() {
      if (!confirming.value || busy.value) return;
      dismiss();
      const { turn, actions, t } = props;
      if (!props.active) {
        notice.value = t("room.abort.alreadyEnded");
        return;
      }
      if (!props.allowed || !valid() || !actions.abort) {
        failure.value = t("room.abort.unavailable");
        return;
      }
      busy.value = true;
      try {
        const result = await actions.abort(turn);
        switch (result.state) {
          case "confirmed":
            break;
          case "already-ended":
            notice.value = t("room.abort.alreadyEnded");
            break;
          case "result-pending":
            notice.value = t("room.abort.resultPending");
            break;
          case "not-found":
            failure.value = t("room.abort.notFound");
            break;
          case "offline":
            failure.value = t("room.abort.offline");
            break;
          case "unconfirmed":
            failure.value = t("room.abort.unconfirmed");
            break;
          case "failed":
            failure.value = t("room.abort.failed", { reason: result.reason });
            break;
        }
      } catch {
        failure.value = t("room.abort.unconfirmed");
      } finally {
        try {
          await actions.refresh?.(turn);
        } catch {
          failure.value ||= t("room.abort.refreshFailed");
        }
        busy.value = false;
      }
    }
    return () => {
      const { t } = props;
      return [
        ((props.active && valid()) || busy.value) &&
          cardButton(t("room.abort.action"), "ghost", {
            class: "tc-abort-button",
            ref: trigger,
            disabled: !props.allowed || busy.value,
            "aria-busy": String(busy.value),
            onClick: () => {
              notice.value = "";
              failure.value = "";
              confirming.value = true;
            },
          }),
        failure.value &&
          h("span", { class: "tc-abort-error", role: "alert" }, failure.value),
        notice.value &&
          h("span", { class: "tc-abort-notice", role: "status" }, notice.value),
        confirming.value &&
          h(CardConfirmation, {
            title: t("room.abort.title"),
            message: t("room.abort.confirm", { agent: props.name }),
            label: t("room.abort.action"),
            cancel: t("cancel"),
            danger: true,
            onCancel: dismiss,
            onConfirm: confirm,
          }),
      ];
    };
  },
});

function replyHint(request: WaitRequest, t: Translate) {
  const { reply } = request;
  switch (reply.kind) {
    case "boolean":
      return t("room.wait.hint.boolean");
    case "text":
      return t("room.wait.hint.text");
    case "object":
      return t("room.wait.hint.object", { n: reply.fields.length });
    case "choice":
      if (reply.maxSelections === 1) return t("room.wait.hint.choiceOne");
      return Number.isFinite(reply.maxSelections)
        ? t("room.wait.hint.choiceMany", { n: reply.maxSelections })
        : t("room.wait.hint.choiceUnlimited");
  }
}

export function waitRow(
  request: WaitRequest,
  t: Translate,
  openApproval?: RoomCardActions["openApproval"],
) {
  const { abilityName, toolCall } = request.context;
  const values = toolCall ?? {};
  const isText = (value: unknown): value is string =>
    typeof value === "string" && !!value.trim();
  const argument =
    ["file_path", "command", "path"].map((key) => values[key]).find(isText) ??
    Object.values(values).find(isText);
  const context =
    abilityName && argument
      ? t("room.wait.context.tool", {
          ability: abilityName,
          args: firstLine(argument),
        })
      : abilityName;
  return h(
    "div",
    {
      key: request.requestId,
      class: "tc-wait",
      "data-reply-kind": request.reply.kind,
      "data-request-id": request.requestId,
      "data-status": request.status,
    },
    [
      h("div", { class: "tc-wait-content" }, [
        request.prompt && h("p", request.prompt),
        context && h("p", context),
        h("span", { class: "tc-wait-reply-hint" }, replyHint(request, t)),
      ]),
      openApproval &&
        cardButton(t("room.wait.jump"), "secondary", {
          class: "tc-wait-jump",
          onClick: () => openApproval(request),
        }),
    ],
  );
}
