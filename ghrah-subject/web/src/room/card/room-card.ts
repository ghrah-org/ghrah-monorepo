// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
// SPDX-License-Identifier: Apache-2.0

import { computed, defineComponent, h, ref, useId, watch } from "vue";
import type { PropType } from "vue";
import { cardBody } from "./body.ts";
import { AbortControl, cardButton } from "./controls.ts";
import { cardLabels } from "./labels.ts";
import {
  agentColorIndex,
  derivePhase,
  firstLine,
  formatClock,
  injectedSummary,
  nodeSummary,
  triggerText,
  turnStats,
} from "./model.ts";
import type { Phase } from "./model.ts";
import { compactMetrics, isCompactNode } from "./nodes.ts";
import { activityHeader, statsFooter } from "./summary.ts";
import { preserveReadingPosition } from "./timeline.ts";
import type {
  RoomActivity,
  RoomCardActions,
  TranscriptEntryView,
  TurnCardView,
  TurnDetailView,
  WaitRequest,
} from "./types.ts";

const isActiveTurn = (turn: TurnCardView) =>
  turn.status === "open" || turn.status === "waiting_hitl" || turn.status === "waiting_human_input";

export const RoomCard = defineComponent({
  name: "RoomCard",
  props: {
    roomId: { type: String, required: true },
    projectId: String,
    turn: Object as PropType<TurnCardView>,
    placeholder: Object as PropType<{
      agentId: string;
      startedAt: number;
      phase: "queued" | "preparing";
    }>,
    activity: Object as PropType<RoomActivity>,
    now: Number,
    agentDisplayName: String,
    opener: Object as PropType<TranscriptEntryView | null>,
    replies: Array as PropType<readonly TranscriptEntryView[]>,
    waits: Array as PropType<readonly WaitRequest[]>,
    entries: Array as PropType<readonly TranscriptEntryView[]>,
    detail: Object as PropType<TurnDetailView>,
    actions: Object as PropType<RoomCardActions>,
    loading: Boolean,
    error: String,
    canOperate: Boolean,
    locale: { type: String, default: "zh-CN" },
  },
  setup(props, { slots }) {
    const titleId = useId();
    const bodyId = `${titleId}-body`;
    const t = computed(() => cardLabels(props.locale));
    const detail = computed(() => {
      const { turn, detail } = props;
      return turn &&
        detail?.turn.turn_id === turn.turn_id &&
        detail.turn.agent_name === turn.agent_name &&
        detail.turn.session_id === turn.session_id
        ? detail
        : undefined;
    });
    const nodes = computed(() => detail.value?.nodes ?? []);
    const needsDetail = computed(
      () =>
        !detail.value ||
        (!nodes.value.length && (props.turn?.stats.node_count ?? 0) > 0),
    );
    const compact = computed(() => {
      const [node] = nodes.value;
      return node &&
        nodes.value.length === 1 &&
        !detail.value?.next_before_node_id &&
        isCompactNode(node)
        ? compactMetrics(node)
        : null;
    });
    const live = computed<RoomActivity | undefined>(
      () =>
        props.activity ??
        (props.placeholder ? { ...props.placeholder, steps: 0 } : undefined),
    );
    const now = computed(() => props.now ?? Date.now());
    const phase = computed<Phase>(() => {
      const facts = props.turn
        ? derivePhase(props.turn, nodes.value)
        : ({ kind: "idle" } as const);
      if (finalReply.value) return { kind: "done" };
      if (
        live.value &&
        (facts.kind === "idle" ||
          (facts.kind === "acting" && live.value.lastSignalAt !== undefined))
      ) {
        return { kind: live.value.phase };
      }
      return facts;
    });
    const finalReply = computed(() =>
      props.turn?.status === "open"
        ? props.replies?.find(
            (entry) =>
              entry.ability === "end_task" ||
              (entry.ability === "conversation" &&
                (live.value?.responseAt ?? -1) >= entry.timestamp * 1000),
          )
        : undefined,
    );
    const stats = computed(
      () => props.turn && turnStats(props.turn, now.value),
    );
    const duration = computed(() => {
      const startedAt = live.value?.startedAt;
      if (finalReply.value && startedAt !== undefined) {
        const elapsed = finalReply.value.timestamp * 1000 - startedAt;
        return Number.isFinite(elapsed) ? Math.max(0, elapsed) : null;
      }
      if (stats.value) return stats.value.durationMs;
      return startedAt !== undefined && Number.isFinite(startedAt)
        ? Math.max(0, now.value - startedAt)
        : null;
    });
    const agent = computed(
      () => props.turn?.agent_name ?? props.placeholder?.agentId ?? "",
    );
    const inserts = computed(() =>
      injectedSummary(props.entries ?? [], props.turn?.turn_id ?? ""),
    );
    const storageKey = computed(() =>
      props.turn
        ? `tc-expanded:${JSON.stringify([props.projectId, props.roomId, props.turn.turn_id])}`
        : "",
    );
    const remembered = ref<boolean | null>(null);
    const expanded = computed(
      () => remembered.value ?? (props.turn?.status === "waiting_hitl"
        || props.turn?.status === "waiting_human_input"),
    );
    const earlierBusy = ref(false);
    const earlierFailed = ref(false);
    const recoveryBusy = ref(false);
    const recoveryFailed = ref(false);

    watch(
      storageKey,
      (key) => {
        remembered.value = null;
        earlierBusy.value =
          earlierFailed.value =
          recoveryBusy.value =
          recoveryFailed.value =
            false;
        if (!key) return;
        try {
          const stored = globalThis.sessionStorage?.getItem(key);
          if (stored === "true" || stored === "false")
            remembered.value = stored === "true";
        } catch {
          // 浏览器限制存储时，仍允许在当前卡片上展开。
        }
      },
      { immediate: true },
    );

    watch(
      [storageKey, expanded],
      ([, open]) => {
        if (props.turn && open && needsDetail.value && !props.loading)
          props.actions?.loadDetail?.(props.turn);
      },
      { immediate: true },
    );

    function toggle() {
      remembered.value = !expanded.value;
      try {
        globalThis.sessionStorage?.setItem(
          storageKey.value,
          String(remembered.value),
        );
      } catch {
        // 当前卡片保留用户选择。
      }
    }

    async function loadEarlier(event: MouseEvent) {
      const { turn, actions } = props;
      const cursor = detail.value?.next_before_node_id;
      if (earlierBusy.value || !cursor || !turn || !actions?.loadEarlierNodes)
        return;
      const key = storageKey.value;
      const load = actions.loadEarlierNodes;
      const button = event.currentTarget;
      if (!(button instanceof HTMLElement)) return;
      earlierBusy.value = true;
      earlierFailed.value = false;
      await preserveReadingPosition(button, async () => {
        try {
          await load(turn, cursor);
          if (key === storageKey.value)
            earlierFailed.value = detail.value?.next_before_node_id === cursor;
        } catch {
          if (key === storageKey.value) earlierFailed.value = true;
        } finally {
          if (key === storageKey.value) earlierBusy.value = false;
        }
      });
    }

    async function viewRecovery() {
      const { turn, actions } = props;
      if (
        !actions?.openRecovery ||
        !turn?.recovery_branch_id ||
        recoveryBusy.value
      )
        return;
      const key = storageKey.value;
      recoveryBusy.value = true;
      recoveryFailed.value = false;
      try {
        const opened = await actions.openRecovery(turn);
        if (key === storageKey.value) recoveryFailed.value = !opened;
      } catch {
        if (key === storageKey.value) recoveryFailed.value = true;
      } finally {
        if (key === storageKey.value) recoveryBusy.value = false;
      }
    }

    return () => {
      const { turn, placeholder, actions, locale } = props;
      const labels = t.value;
      const name = props.agentDisplayName?.trim() || agent.value;
      const stamp = turn?.opened_at ?? placeholder?.startedAt;
      const summary =
        compact.value?.tokensBefore != null &&
        compact.value.tokensAfter !== null
          ? labels("room.card.compactTokens", {
              before: compact.value.tokensBefore,
              after: compact.value.tokensAfter,
            })
          : firstLine(props.replies?.at(-1)?.content ?? "") ||
            (turn?.status === "open" && live.value?.preview) ||
            nodeSummary(nodes.value.at(-1));
      return h(
        "article",
        {
          class: [
            "turn-card",
            "room-message-row",
            { "turn-card--compact": compact.value, "room-skeleton": !turn },
          ],
          "data-room-item": "",
          "data-turn-id": turn?.turn_id,
          "data-status": turn?.status ?? placeholder?.phase,
          "data-expanded": String(expanded.value),
          "aria-labelledby": titleId,
          style: {
            "--room-avatar-ring": `var(--agent-a${agentColorIndex(agent.value)}, var(--color-text-muted))`,
          },
        },
        [
          h("div", { class: "tc-rail", "aria-hidden": "true" }, [
            h(
              "span",
              { class: "tc-avatar room-message-avatar" },
              Array.from(name)[0]?.toLocaleUpperCase(locale),
            ),
          ]),
          h("div", { class: "tc-main" }, [
            ...activityHeader(
              {
                id: titleId,
                bodyId,
                turn,
                now: now.value,
                expanded: expanded.value,
                toggle,
                name,
                phase: phase.value,
                stamp: stamp === undefined ? "" : formatClock(stamp, locale),
                trigger: turn
                  ? triggerText(turn, props.opener ?? null, labels)
                  : "",
                elapsed: duration.value,
                compact: compact.value,
                live: live.value,
                activity:
                  !finalReply.value && turn?.status === "open"
                    ? live.value
                    : undefined,
              },
              labels,
              props.projectId && turn && actions?.abort
                ? h(AbortControl, {
                    key: storageKey.value,
                    turn,
                    name,
                    active: isActiveTurn(turn) && !finalReply.value,
                    allowed: props.canOperate,
                    actions,
                    t: labels,
                  })
                : null,
            ),
            slots.turnControls?.(),
            inserts.value.injected || inserts.value.waiting
              ? h(
                  "p",
                  { class: "tc-injected" },
                  labels("room.card.injected", {
                    injected: inserts.value.injected,
                    waiting: inserts.value.waiting,
                  }),
                )
              : null,
            !expanded.value && summary && h("p", { class: "tc-last" }, summary),
            turn &&
              cardBody({
                id: bodyId,
                titleId,
                turn,
                expanded: expanded.value,
                detail: detail.value,
                loading: props.loading,
                error: props.error,
                earlierBusy: earlierBusy.value,
                earlierFailed: earlierFailed.value,
                replies: props.replies,
                inserts: inserts.value,
                waits: isActiveTurn(turn)
                  ? (props.waits ?? []).filter(
                      (wait) =>
                        wait.turnId === turn.turn_id &&
                        wait.agentId === turn.agent_name &&
                        wait.status === "pending",
                    )
                  : [],
                waitSlot: slots.waits,
                actions,
                locale,
                t: labels,
                loadEarlier,
              }),
            turn?.recovery_branch_id &&
              h("p", { class: "tc-recovery" }, [
                labels("room.card.recovery"),
                " ",
                h("code", turn.recovery_branch_id),
                " ",
                actions?.openRecovery &&
                  cardButton(labels("room.abort.openRecovery"), "ghost", {
                    disabled: recoveryBusy.value,
                    onClick: viewRecovery,
                  }),
                recoveryFailed.value &&
                  h(
                    "span",
                    { class: "tc-error", role: "alert" },
                    labels("room.abort.recoveryUnavailable"),
                  ),
              ]),
            expanded.value &&
              turn &&
              stats.value &&
              turn.status !== "open" &&
              statsFooter(turn, stats.value, labels),
          ]),
        ],
      );
    };
  },
});
