// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
// SPDX-License-Identifier: Apache-2.0

import { h } from "vue";
import type { VNodeChild } from "vue";
import { entryContent } from "./content.ts";
import { cardButton, waitRow } from "./controls.ts";
import type { injectedSummary, Translate } from "./model.ts";
import { insertNote, timeline } from "./timeline.ts";
import type {
  RoomCardActions,
  TranscriptEntryView,
  TurnCardView,
  TurnDetailView,
  WaitRequest,
} from "./types.ts";

interface BodyView {
  id: string;
  titleId: string;
  turn: TurnCardView;
  expanded: boolean;
  detail?: TurnDetailView;
  loading: boolean;
  error?: string;
  earlierBusy: boolean;
  earlierFailed: boolean;
  replies?: readonly TranscriptEntryView[];
  inserts: ReturnType<typeof injectedSummary>;
  waits: readonly WaitRequest[];
  waitSlot?: () => VNodeChild;
  actions?: RoomCardActions;
  locale: string;
  t: Translate;
  loadEarlier(event: MouseEvent): void;
}

function renderSteps(view: BodyView) {
  const { detail, turn, t } = view;
  const loading = () =>
    h("div", { class: "tc-skeleton", role: "status" }, t("room.card.loading"));
  if (view.loading || (!detail && !view.error)) return loading();
  if (
    view.error &&
    (!detail || (!detail.nodes.length && turn.stats.node_count))
  ) {
    return h("div", { class: "tc-error" }, [
      h("p", { role: "alert" }, t("room.card.loadFailed")),
      cardButton(t("room.card.retry"), "secondary", {
        onClick: () => view.actions?.loadDetail?.(turn),
      }),
    ]);
  }
  if (detail?.nodes.length)
    return timeline(detail, view.inserts, t, view.locale, view.titleId);
  if (turn.stats.node_count) return loading();
  return h("div", { class: "tc-empty" }, t("room.card.emptyNodes"));
}

function renderReply(entry: TranscriptEntryView, t: Translate) {
  const blocks = entry.blocks;
  const content =
    blocks?.length &&
    entry.content &&
    !blocks.some((item) => item.type === "text")
      ? [{ type: "text" as const, text: entry.content }, ...blocks]
      : blocks;
  return entryContent(t, entry.content, content, {
    key: entry.entry_id,
    class: "tc-reply",
    "data-ability": entry.ability,
  });
}

export function cardBody(view: BodyView) {
  const { id, expanded, detail, actions, inserts, t } = view;
  const earlierSteps = detail?.steps_before;
  const earlierLabel = earlierSteps
    ? t("room.card.earlierSteps", { n: earlierSteps })
    : t("room.card.earlierNodes");
  return h(
    "section",
    {
      id,
      class: "tc-body",
      hidden: !expanded,
      "aria-hidden": String(!expanded),
    },
    expanded
      ? [
          detail?.next_before_node_id &&
            actions?.loadEarlierNodes &&
            h("div", { class: "tc-earlier" }, [
              cardButton(
                view.earlierBusy ? t("room.card.loading") : earlierLabel,
                "ghost",
                {
                  "aria-disabled": String(view.earlierBusy),
                  "aria-busy": String(view.earlierBusy),
                  onClick: view.loadEarlier,
                },
              ),
              view.earlierFailed &&
                h(
                  "p",
                  { class: "tc-error", role: "alert" },
                  t("room.card.loadFailed"),
                ),
            ]),
          renderSteps(view),
          ...(view.replies?.map((entry) => renderReply(entry, t)) ?? []),
          inserts.waiting
            ? h("div", { class: "insert-waiting" }, [
                t("room.insert.waiting"),
                ...inserts.waitingInserts.map((entry) => insertNote(t, entry)),
              ])
            : null,
          view.waits.length || view.waitSlot
            ? h("div", { class: "tc-wait-list" }, [
                ...view.waits.map((wait) =>
                  waitRow(wait, t, actions?.openApproval),
                ),
                view.waitSlot?.(),
              ])
            : null,
        ]
      : [],
  );
}
