import { createApp, h, ref } from "vue";
import {
  DeliveryList,
  RoomCard,
  roomCardStyles,
} from "../../../../ghrah-subject/web/src/room/room-card.ts";
import type {
  ActionNode,
  TranscriptEntryView,
  TurnCardView,
  TurnDetailView,
} from "../../../../ghrah-subject/web/src/room/room-card.ts";

const params = new URLSearchParams(location.search);
const scenario = params.get("case");
const opened = "2026-11-26T02:00:00Z";
const now = Date.parse(opened) + 6000;
const turn = ref<TurnCardView>({
  turn_id: "turn-1",
  session_id: "session-1",
  agent_name: "agent-1",
  turn_index: 1,
  opened_at: opened,
  status:
    scenario === "wait"
      ? "waiting_hitl"
      : scenario === "abort" || scenario === "live"
        ? "open"
        : "closed",
  stats: {
    steps: 2,
    node_count: 2,
    duration_ms: 6000,
    token_input: 1400,
    token_output: 200,
    cache_hit_rate: 0.5,
  },
});

function node(
  id: string,
  ability: string,
  more: Partial<ActionNode> = {},
): ActionNode {
  return {
    id,
    ability_names: [ability],
    metadata: {},
    action_results: [],
    messages_delta: [],
    ...more,
  };
}
const allNodes = [node("node-1", "read_file"), node("node-2", "write_file")];
const compactNode = node("node-compact", "compact", {
  is_snapshot: true,
  metadata: {
    node_kind: "compact",
    trigger_source: "manual",
    tokens_before: 9000,
    tokens_after: 3000,
    post_check: "over_budget",
  },
  messages_snapshot: [
    { role: "ai", content_blocks: [{ type: "text", text: "Snapshot text" }] },
  ],
});
const visibleNodes = scenario === "compact" ? [compactNode] : allNodes;

function entry(
  details: Partial<TranscriptEntryView> = {},
): TranscriptEntryView {
  return {
    entry_id: "entry-1",
    author: "Ada",
    author_type: "human",
    content: "Check the logs.",
    timestamp: Date.parse(opened) / 1000,
    targets: [],
    deliveries: [],
    ...details,
  };
}

const detail = ref<TurnDetailView | undefined>(
  scenario === "retry"
    ? undefined
    : {
        turn: turn.value,
        nodes: scenario === "page" ? [allNodes[1]!] : visibleNodes,
        steps_before: scenario === "page" ? 1 : 0,
        next_before_node_id: scenario === "page" ? "node-2" : null,
      },
);
const reply = entry({
  entry_id: "reply-1",
  author_type: "agent",
  author: "Coder",
  ability: "end_task",
  content: "Durable **reply**\nnext line",
  timestamp: now / 1000,
});
const delivery = {
  delivery_id: "delivery-b",
  recipient_id: "b",
  turn_id: "turn-1",
  display_state: "queued",
  queue_position: 2,
  injection_step: null,
  cancelable: true,
};
const counts = ref({
  detail: 0,
  page: 0,
  approval: "",
  abort: 0,
  refresh: 0,
  recovery: 0,
  delivery: "",
});
const error = ref("");
const replies = ref<TranscriptEntryView[]>(
  scenario === "summary" ? [reply] : [],
);
const scrollRows = Array.from({ length: 8 }, (_, idx) =>
  h("p", { key: idx, style: "height: 28px" }, "Earlier message"),
);

createApp({
  setup: () => () =>
    h(
      "main",
      { class: "room-card-surface", "data-theme": params.get("theme") },
      [
        h("style", roomCardStyles),
        h(
          "style",
          `body { margin: 0; font-family: system-ui; } main { background: var(--color-surface); }
       .fixture-history { width:min(100%, 56rem); margin:auto; max-height: 16rem; overflow: auto; }
       .fixture-history:has(.tc-earlier) { overflow-anchor: none; }`,
        ),
        h("div", { class: "fixture-history", "data-room-scroll": "" }, [
          ...(scenario === "page" ? scrollRows : []),
          h(RoomCard, {
            projectId: "project-1",
            roomId: params.get("room") ?? "room-1",
            locale: "en",
            now,
            turn: turn.value,
            detail: detail.value,
            agentDisplayName: "Coder",
            opener: entry(),
            replies: replies.value,
            error: error.value,
            canOperate: true,
            activity:
              scenario === "live"
                ? {
                    phase: "generating",
                    preview: "Draft line",
                    startedAt: now - 4000,
                    steps: 1,
                  }
                : undefined,
            entries:
              scenario === "page"
                ? [
                    entry({
                      deliveries: [
                        {
                          ...delivery,
                          display_state: "consumed",
                          delivery_policy: "inject",
                          injection_step: 2,
                        },
                      ],
                    }),
                  ]
                : undefined,
            waits:
              scenario === "wait"
                ? [
                    {
                      requestId: "approval-1",
                      turnId: "turn-1",
                      agentId: "agent-1",
                      prompt: "Confirm the change",
                      reply: { kind: "boolean" },
                      context: {
                        abilityName: "write_file",
                        toolCall: { file_path: "/sample" },
                      },
                      status: "pending",
                    },
                    {
                      requestId: "foreign",
                      turnId: "other",
                      agentId: "agent-1",
                      prompt: "Other Room",
                      reply: { kind: "text" },
                      context: {},
                      status: "pending",
                    },
                  ]
                : undefined,
            actions: {
              loadDetail: () => {
                counts.value.detail++;
                if (scenario !== "retry") return;
                if (counts.value.detail === 1)
                  setTimeout(() => {
                    error.value = "offline";
                  }, 70);
                else {
                  error.value = "";
                  turn.value = {
                    ...turn.value,
                    stats: { ...turn.value.stats, node_count: 0, steps: 0 },
                  };
                  detail.value = { turn: turn.value, nodes: [] };
                }
              },
              loadEarlierNodes: async (requested, cursor) => {
                counts.value.page++;
                if (requested.turn_id !== "turn-1" || cursor !== "node-2")
                  return;
                await new Promise((resolve) => setTimeout(resolve, 50));
                detail.value = { turn: turn.value, nodes: allNodes };
              },
              openApproval: (request) => {
                counts.value.approval = request.requestId;
              },
              abort: async () => {
                counts.value.abort++;
                return { state: "confirmed" };
              },
              refresh: async () => {
                counts.value.refresh++;
                turn.value = {
                  ...turn.value,
                  status: "aborted",
                  recovery_branch_id: "branch-1",
                };
              },
              openRecovery: async () => {
                counts.value.recovery++;
                return true;
              },
            },
          }),
          ...(scenario === "page"
            ? Array.from({ length: 5 }, (_, i) =>
                h("p", { key: `later${i}` }, "Later message"),
              )
            : []),
        ]),
        scenario === "live" &&
          h(
            "button",
            {
              onClick: () => {
                replies.value = [reply];
              },
            },
            "Add reply",
          ),
        scenario === "delivery" &&
          h(DeliveryList, {
            entry: entry({
              targets: ["a", "b"],
              deliveries: [
                delivery,
                {
                  ...delivery,
                  delivery_id: "delivery-a",
                  recipient_id: "a",
                  display_state: "failed",
                },
                delivery,
              ],
            }),
            recipientId: (id: string) => id,
            recipientName: (id: string) => id.toUpperCase(),
            turnIds: new Set(["turn-1"]),
            canOperate: true,
            locale: "en",
            actions: {
              locate: (id: string) => {
                counts.value.delivery = id;
              },
              cancel: async (id: string) => {
                counts.value.delivery = `cancel:${id}`;
              },
              checkRetry: async () => true,
              retry: async (id: string) => {
                counts.value.delivery = `retry:${id}`;
              },
            },
          }),
        h("output", { hidden: true }, JSON.stringify(counts.value)),
      ],
    ),
}).mount("#app");
