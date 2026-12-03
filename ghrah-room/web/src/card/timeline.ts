// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
// SPDX-License-Identifier: Apache-2.0

import { h, nextTick } from "vue";
import type { VNodeChild } from "vue";
import { entryContent } from "./content.ts";
import { firstLine, formatClock, formatTokens, nodeSummary } from "./model.ts";
import type { injectedSummary, Translate } from "./model.ts";
import {
  chainToken,
  compactMetrics,
  compactWarnings,
  nodeClass,
  nodeError,
  nodeStatus,
} from "./nodes.ts";
import type {
  ActionNode,
  TranscriptEntryView,
  TurnDetailView,
} from "./types.ts";

function renderNode(
  node: ActionNode,
  t: Translate,
  locale: string,
  idPrefix: string,
) {
  const kind = nodeClass(node);
  const status = nodeStatus(node);
  const error = nodeError(node);
  const usage = node.metadata.token_usage;
  const total =
    usage && typeof usage === "object" && "total_tokens" in usage
      ? usage.total_tokens
      : null;
  const time = node.timestamp ? formatClock(node.timestamp, locale) : "";
  const tokens =
    typeof total === "number" && Number.isFinite(total)
      ? t("room.node.tokens", { n: formatTokens(total) })
      : "";
  const meta = [time, tokens].filter(Boolean).join(" · ");
  const metrics = kind === "compact" ? compactMetrics(node) : null;
  const labels = [];
  if (metrics?.tokensBefore != null && metrics.tokensAfter !== null) {
    labels.push(
      t("room.card.compactTokens", {
        before: metrics.tokensBefore,
        after: metrics.tokensAfter,
      }),
    );
  }
  if (metrics?.summarizedRange)
    labels.push(
      t("room.node.range", { range: metrics.summarizedRange.join("…") }),
    );
  if (metrics?.keptRecentNodes != null)
    labels.push(t("room.node.kept", { n: metrics.keptRecentNodes }));
  if (metrics?.postCheck)
    labels.push(t("room.node.check", { status: metrics.postCheck }));
  const warnings = metrics ? compactWarnings(node) : null;
  const messages = metrics
    ? (node.messages_snapshot ?? [])
    : node.messages_delta;
  const title = metrics ? "" : nodeSummary(node);
  const detailId = `${idPrefix}-node-${node.id}`;
  return h(
    "div",
    {
      key: node.id,
      class: ["node", `node--${kind}`, status && `node--status-${status}`],
      "data-status": status,
      "data-turn-node": node.id,
      tabindex: -1,
    },
    [
      h("span", { class: "node-rail", "aria-hidden": "true" }, [
        h("span", {
          class: "node-dot",
          style: { background: chainToken(kind) },
        }),
      ]),
      h("div", { class: "node-main" }, [
        h("span", { class: "node-verb" }, t(`room.verb.${kind}`)),
        title && h("span", { class: "node-title" }, title),
        (meta || status) &&
          h("span", { class: "node-meta" }, [
            meta,
            meta && status ? " · " : "",
            status &&
              h(
                "span",
                { class: { "node-status--failed": status === "failed" } },
                t(`room.node.status.${status}`),
              ),
          ]),
        labels.length
          ? h("p", { class: "node-meta" }, labels.join(" · "))
          : null,
        error && h("p", { class: "node-error" }, error),
        warnings?.degraded &&
          h("p", { class: "node-error" }, t("actionChain.compactDegraded")),
        warnings?.overBudget &&
          h("p", { class: "node-error" }, t("actionChain.compactOverBudget")),
        warnings?.truncatedSummaryInput &&
          h(
            "p",
            { class: "node-error" },
            t("actionChain.compactTruncatedInput"),
          ),
        messages.length || metrics
          ? h("details", [
              h(
                "summary",
                { "aria-controls": detailId },
                t(
                  metrics
                    ? "actionChain.compactSnapshotTitle"
                    : "actionChain.detailMessages",
                ),
              ),
              h("div", { id: detailId, class: "node-detail" }, [
                metrics &&
                  h(
                    "p",
                    t("actionChain.compactSnapshotCount", {
                      count: messages.length,
                    }),
                  ),
                metrics &&
                  !messages.length &&
                  h("p", t("room.node.emptySnapshot")),
                ...messages.map((message) =>
                  h("div", [
                    h("p", { class: "node-meta" }, [
                      message.role,
                      message.source ? ` · ${message.source}` : "",
                    ]),
                    entryContent(t, "", message.content_blocks),
                  ]),
                ),
              ]),
            ])
          : null,
      ]),
    ],
  );
}

export function insertNote(
  t: Translate,
  entry: TranscriptEntryView,
  step?: number,
) {
  const excerpt = firstLine(entry.content);
  return h(
    "p",
    {
      class: "insert-note--inline",
      key: entry.entry_id,
      "data-insert-mode": "inline",
      "data-injection-step": step,
    },
    [
      h(
        "span",
        { class: "insert-anchor" },
        step === undefined
          ? t("room.insert.waitingEntry", { excerpt })
          : t("room.insert.inline", { n: step, excerpt }),
      ),
    ],
  );
}

export function timeline(
  detail: TurnDetailView | undefined,
  inserts: ReturnType<typeof injectedSummary>,
  t: Translate,
  locale: string,
  idPrefix: string,
) {
  const nodes = detail?.nodes ?? [];
  let step = detail?.steps_before ?? 0;
  const byStep = new Map<number, typeof inserts.inlineInserts>();
  for (const item of inserts.inlineInserts) {
    if (item.step <= step) continue;
    const sameStep = byStep.get(item.step) ?? [];
    sameStep.push(item);
    byStep.set(item.step, sameStep);
  }
  const rows: VNodeChild[] = [];
  for (const node of nodes) {
    rows.push(renderNode(node, t, locale, idPrefix));
    if (
      node.metadata.node_kind === "compact" ||
      node.metadata.node_kind === "incomplete"
    )
      continue;
    const after = byStep.get(++step);
    if (after)
      rows.push(...after.map((item) => insertNote(t, item.entry, item.step)));
    byStep.delete(step);
  }
  return [
    rows.length ? h("div", { class: "tc-timeline" }, rows) : null,
    ...[...byStep.values()]
      .flat()
      .map((item) => insertNote(t, item.entry, item.step)),
  ];
}

export async function preserveReadingPosition(
  button: HTMLElement,
  load: () => Promise<void>,
) {
  const container = button.closest<HTMLElement>("[data-room-scroll]");
  const top = container?.getBoundingClientRect().top;
  const anchor = [
    ...(button
      .closest(".tc-body")
      ?.querySelectorAll<HTMLElement>("[data-turn-node]") ?? []),
  ].find(
    (row) => top === undefined || row.getBoundingClientRect().bottom > top,
  );
  const offset = anchor?.getBoundingClientRect().top;
  const hadFocus = document.activeElement === button;
  await load();
  await nextTick();
  if (container && anchor?.isConnected && offset !== undefined) {
    container.scrollTop += anchor.getBoundingClientRect().top - offset;
  }
  if (
    hadFocus &&
    !button.isConnected &&
    document.activeElement === document.body
  ) {
    anchor?.focus({ preventScroll: true });
  }
}
