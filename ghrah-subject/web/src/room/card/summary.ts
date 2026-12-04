// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
// SPDX-License-Identifier: Apache-2.0

import { h } from "vue";
import type { VNode } from "vue";
import {
  formatCacheRate,
  formatDuration,
  formatTokens,
  phaseText,
} from "./model.ts";
import type { Phase, Translate, turnStats } from "./model.ts";
import type { compactMetrics } from "./nodes.ts";
import type { RoomActivity, TurnCardView } from "./types.ts";

interface Header {
  id: string;
  bodyId: string;
  expanded: boolean;
  turn?: TurnCardView;
  live?: RoomActivity;
  activity?: RoomActivity;
  phase: Phase;
  name: string;
  trigger: string;
  stamp: string;
  elapsed: number | null;
  compact: ReturnType<typeof compactMetrics> | null;
  now: number;
  toggle(): void;
}

export function activityHeader(
  view: Header,
  t: Translate,
  control: VNode | null,
) {
  const label = phaseText(view.phase, t);
  const ability =
    ["recent_step", "drafting"].includes(view.phase.kind) && view.live?.ability;
  const steps = view.activity?.steps;
  const signalAt = view.live?.lastSignalAt;
  const compact = view.compact;
  return [
    view.trigger && h("p", { class: "tc-trigger" }, view.trigger),
    h("header", { class: "tc-head" }, [
      h("span", { class: "tc-ident" }, [
        h("span", { id: view.id, class: "tc-name" }, view.name),
        compact &&
          h(
            "span",
            { class: "tc-badge--compact" },
            compact.triggerSource
              ? t("actionChain.compactBadge", { source: compact.triggerSource })
              : t("room.verb.compact"),
          ),
      ]),
      view.stamp &&
        h(
          "time",
          { class: "tc-time", datetime: view.turn?.opened_at },
          view.stamp,
        ),
      label &&
        h("span", { class: "tc-activity" }, [
          h("span", {
            class: ["tc-phase-dot", `tc-phase--${view.phase.kind}`],
            "aria-hidden": "true",
          }),
          h("span", { class: "tc-phase-text" }, label),
          ability && h("span", ability),
          steps ? h("span", t("room.activity.steps", { n: steps })) : null,
          view.elapsed !== null &&
            h("span", { class: "tc-elapsed" }, formatDuration(view.elapsed)),
          view.phase.kind === "stale" &&
            signalAt !== undefined &&
            h(
              "span",
              { class: "tc-elapsed" },
              t("room.activity.signalAge", {
                duration: formatDuration(Math.max(0, view.now - signalAt)),
              }),
            ),
        ]),
      view.turn &&
        h(
          "button",
          {
            class: "tc-toggle",
            type: "button",
            "aria-expanded": String(view.expanded),
            "aria-controls": view.bodyId,
            onClick: view.toggle,
            "aria-label": t(
              view.expanded ? "room.card.collapse" : "room.card.expand",
              { name: view.name },
            ),
          },
          [h("span", { class: "tc-chevron", "aria-hidden": "true" })],
        ),
      control,
      h(
        "span",
        { class: "sr-only tc-live", "aria-live": "polite" },
        view.phase.kind === "acting" ? t("room.phase.recent_step") : label,
      ),
    ]),
  ];
}

export function statsFooter(
  turn: TurnCardView,
  stats: ReturnType<typeof turnStats>,
  t: Translate,
) {
  const labels = [
    t("room.card.turnIndex", { n: turn.turn_index }),
    t("room.card.steps", { n: stats.steps }),
    formatDuration(stats.durationMs),
    t("room.card.tokens", {
      in: formatTokens(stats.tokens.input),
      out: formatTokens(stats.tokens.output),
    }),
    t("room.card.cache", { rate: formatCacheRate(stats.cacheHitRate) }),
  ];
  return h(
    "footer",
    { class: "tc-foot", "aria-label": labels.join(" · ") },
    labels.flatMap((label, index) => [
      index
        ? h("span", { class: "tc-stat-sep", "aria-hidden": "true" }, "·")
        : null,
      h("span", { class: "tc-stat" }, label),
    ]),
  );
}
