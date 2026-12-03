import type { ObserverHost } from "@ghrah/observer-web/host";
import type { PropType } from "vue";
import { defineComponent, h, nextTick, onMounted, onUnmounted, ref, shallowRef } from "vue";
import type { ProjectComposerScope, ProjectRoomScope } from "./composer-slot.ts";
import { RoomCard, roomCardStyles } from "./room-card.ts";
import type { RoomActivity, TranscriptEntryView, TurnCardView } from "./room-card.ts";

const TRANSCRIPT = "/api/project-room/transcript";
const states = ["pending", "processing", "completed", "failed", "interrupted"] as const;
type State = (typeof states)[number];

interface Turn {
  readonly sequence: string;
  readonly turn_id: string;
  readonly message_id: string;
  readonly client_request_id: string | null;
  readonly agent_name: string;
  readonly session_id: string;
  readonly state: State;
  readonly text: string;
  readonly error: string | null;
  readonly submitted_at: string | null;
  readonly started_at: string | null;
  readonly finished_at: string | null;
  readonly reply: { readonly message_id: string; readonly text: string } | null;
}

interface Snapshot {
  readonly project_id: string;
  readonly room_id: string;
  readonly title: string;
  readonly read_only: boolean;
  readonly turns: readonly Turn[];
  readonly next_before: string | null;
}

const styles = `
.project-room { display:grid; grid-template-rows:auto minmax(0,1fr) auto; gap:12px;
  box-sizing:border-box; block-size:100%; max-inline-size:68rem; margin-inline:auto;
  padding:clamp(8px,2dvh,20px) clamp(8px,3vw,24px); }
.project-room h2,.project-room .project-room-notice { margin:0 }
.project-room-history { min-block-size:0; overflow-y:auto; overscroll-behavior-y:contain; }
.project-room-history ol { list-style:none; margin:0; padding:0; }
.project-room-history li + li { margin-block-start:12px; }
.project-room-opener { white-space:pre-wrap; overflow-wrap:anywhere; margin:0; }
.project-room-history .project-room-more { display:block; margin:0 auto 12px; }
`;

function record(input: unknown): input is Record<string, unknown> {
  return typeof input === "object" && input !== null && !Array.isArray(input);
}

function optionalText(input: unknown): input is string | null {
  return input === null || typeof input === "string";
}

function sequence(input: unknown): input is string {
  return typeof input === "string" && /^[1-9][0-9]{0,18}$/.test(input);
}

function isTurn(input: unknown): input is Turn {
  if (!record(input) || !sequence(input.sequence)
      || typeof input.turn_id !== "string" || typeof input.message_id !== "string"
      || typeof input.agent_name !== "string" || typeof input.session_id !== "string"
      || typeof input.text !== "string" || !optionalText(input.client_request_id)
      || !optionalText(input.error) || !optionalText(input.submitted_at)
      || !optionalText(input.started_at) || !optionalText(input.finished_at)
      || !states.some((state) => state === input.state)) return false;
  return input.state === "completed"
    ? record(input.reply) && typeof input.reply.message_id === "string" && typeof input.reply.text === "string"
    : input.reply === null;
}

function decode(input: unknown, scope: ProjectRoomScope): Snapshot {
  if (!record(input) || input.project_id !== scope.projectId || input.room_id !== scope.roomId
      || typeof input.title !== "string" || typeof input.read_only !== "boolean"
      || !Array.isArray(input.turns) || !input.turns.every(isTurn)
      || (input.next_before !== null && !sequence(input.next_before))) {
    throw new TypeError("无法读取 Project Room 轮次");
  }
  return {
    project_id: scope.projectId, room_id: scope.roomId, title: input.title,
    read_only: input.read_only, turns: input.turns, next_before: input.next_before,
  };
}

function active(turn: Turn) {
  return turn.state === "pending" || turn.state === "processing";
}

function entry(
  entry_id: string, author: string, author_type: "human" | "agent", content: string, timestamp: number,
): TranscriptEntryView {
  return { entry_id, author, author_type, content, timestamp, targets: [], deliveries: [] };
}

function turnRow(row: Turn, scope: ProjectRoomScope, now: number) {
  const submitted = Date.parse(row.submitted_at ?? "");
  const started = Date.parse(row.started_at ?? "");
  const finished = Date.parse(row.finished_at ?? "");
  const opener = entry(row.message_id, "你", "human", row.text, submitted);
  const reply = row.reply && entry(row.reply.message_id, row.agent_name, "agent", row.reply.text, finished);
  const status = active(row) ? "open"
    : row.state === "completed" ? "closed"
    : row.state === "failed" ? "failed"
    : row.error === "TURN_ABORTED" ? "aborted" : "interrupted";
  const turn: TurnCardView = {
    turn_id: row.turn_id, agent_name: row.agent_name, session_id: row.session_id,
    status, turn_index: Number(row.sequence), opened_at: row.submitted_at ?? "",
    abort_reason: row.error, stats: {
      node_count: 0, steps: 0,
      duration_ms: Number.isFinite(finished - started) ? Math.max(0, finished - started) : null,
      token_input: null, token_output: null, cache_hit_rate: null,
    },
  };
  const activity: RoomActivity | undefined = active(row) ? {
    phase: row.state === "pending" ? "queued" : "generating",
    startedAt: Number.isFinite(started) ? started : submitted, steps: 0,
  } : undefined;
  return h("li", { key: turn.turn_id }, [
    h("div", { class: "room-message-row", "data-message-id": row.message_id }, [
      h("span", { class: "room-message-avatar" }, "你"),
      h("p", { class: "project-room-opener" }, row.text),
    ]),
    h(RoomCard, {
      ...scope, turn, opener, replies: reply ? [reply] : [], activity, now,
      detail: { turn, nodes: [] },
    }),
  ]);
}

export default defineComponent({
  props: {
    host: { type: Object as PropType<ObserverHost>, required: true },
    scope: { type: Object as PropType<ProjectRoomScope>, required: true },
  },
  setup({ host, scope }, { slots }) {
    const snapshot = shallowRef<Snapshot | null>(null);
    const turns = shallowRef<readonly Turn[]>([]);
    const before = ref<string | null>(null);
    const history = ref<HTMLElement | null>(null);
    const issue = ref("");
    const olderIssue = ref("");
    const loadingOlder = ref(false);
    const now = ref(Date.now());
    const lifetime = new AbortController();
    let timer: number | undefined;
    let pending: Promise<void> | undefined;
    let loadedEarlier = false;

    async function read(cursor?: string) {
      return decode(await host.request(TRANSCRIPT, "POST", {
        body: { project_id: scope.projectId, room_id: scope.roomId, ...(cursor ? { before: cursor } : {}) },
        signal: lifetime.signal,
      }), scope);
    }

    function merge(rows: readonly Turn[]) {
      const indexed = new Map(turns.value.map((turn) => [turn.turn_id, turn]));
      for (const row of rows) indexed.set(row.turn_id, row);
      turns.value = [...indexed.values()].sort((a, b) => BigInt(a.sequence) < BigInt(b.sequence) ? -1 : 1);
    }

    async function refreshPage() {
      try {
        const page = await read();
        if (lifetime.signal.aborted) return;
        const scroller = history.value;
        const atBottom = !scroller || scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight < 48;
        if (!loadedEarlier) before.value = page.next_before;
        snapshot.value = page;
        merge(page.turns);
        issue.value = "";
        if (atBottom) {
          await nextTick();
          if (scroller) scroller.scrollTop = scroller.scrollHeight;
        }
      } catch (error) {
        if (lifetime.signal.aborted) return;
        const code = error instanceof Error && "code" in error ? error.code : undefined;
        issue.value = code === "NOT_FOUND" ? "此 Project 下没有该 Room。" : "暂时无法读取轮次，正在重试。";
      }
    }

    function refresh(): Promise<void> {
      if (lifetime.signal.aborted) return Promise.resolve();
      if (pending) return pending;
      clearTimeout(timer);
      pending = refreshPage().finally(() => {
        pending = undefined;
        if (!lifetime.signal.aborted) {
          now.value = Date.now();
          timer = window.setTimeout(refresh, turns.value.some(active) ? 350 : 1500);
        }
      });
      return pending;
    }

    async function earlier() {
      if (loadingOlder.value || !before.value) return;
      loadingOlder.value = true;
      olderIssue.value = "";
      const scroller = history.value;
      try {
        const page = await read(before.value);
        if (lifetime.signal.aborted) return;
        const height = scroller?.scrollHeight ?? 0;
        const top = scroller?.scrollTop ?? 0;
        loadedEarlier = true;
        before.value = page.next_before;
        merge(page.turns);
        await nextTick();
        if (scroller) scroller.scrollTop = top + scroller.scrollHeight - height;
      } catch {
        if (!lifetime.signal.aborted) olderIssue.value = "暂时无法读取更早的轮次。";
      } finally {
        loadingOlder.value = false;
      }
    }

    let unsubscribe: (() => void) | undefined;
    onMounted(() => {
      unsubscribe = host.connection.subscribe((state) => { if (state === "connected") void refresh(); });
      window.addEventListener("focus", refresh);
      void refresh();
    });
    onUnmounted(() => {
      window.removeEventListener("focus", refresh);
      unsubscribe?.();
      lifetime.abort();
      clearTimeout(timer);
    });

    return () => {
      const current = snapshot.value;
      const composer: ProjectComposerScope = {
        ...scope,
        readOnly: !current || current.read_only,
        seenRequestIds: new Set(turns.value.flatMap((turn) => turn.client_request_id ? [turn.client_request_id] : [])),
        refresh,
      };
      return h("section", { class: "project-room room-card-surface", "aria-label": "Project Room 聊天" }, [
        h("style", styles + roomCardStyles),
        h("header", [
          h("h2", current?.title ?? "Room 聊天"),
          current?.read_only && h("p", { class: "project-room-notice" }, "此 Room 只读。"),
          issue.value && h("p", { class: "project-room-notice", role: "status" }, issue.value),
        ]),
        h("div", { class: "project-room-history", ref: history, "data-room-scroll": "",
          role: "region", "aria-label": "聊天记录", tabindex: 0 }, [
          before.value && h("button", { class: "project-room-more", type: "button",
            disabled: loadingOlder.value, onClick: earlier }, "读取更早的轮次"),
          olderIssue.value && h("p", { role: "alert" }, olderIssue.value),
          current && !turns.value.length && h("p", "暂无消息。"),
          h("ol", turns.value.map((row) => turnRow(row, scope, now.value))),
        ]),
        current && slots.composer?.(composer),
      ]);
    };
  },
});
