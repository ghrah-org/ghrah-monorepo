import type { ObserverHost } from "@ghrah/observer-web/host";
import type { PropType } from "vue";
import { defineComponent, h, nextTick, onBeforeUnmount, onMounted, onUnmounted, ref, shallowRef } from "vue";
import type { ProjectComposerScope, ProjectRoomAddress, ProjectRoomScope } from "./composer-slot.ts";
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

interface ViewportPosition {
  readonly bottom: boolean;
  readonly turnId?: string;
  readonly offset: number;
}

interface RoomView {
  readonly snapshot: Snapshot;
  readonly turns: readonly Turn[];
  readonly before: string | null;
  readonly loadedEarlier: boolean;
  readonly position: ViewportPosition;
}

const savedViews = new WeakMap<object, RoomView>();

const styles = `
.project-room { display:grid; grid-template-rows:auto minmax(0,1fr) auto;
  box-sizing:border-box; block-size:100%; min-block-size:0; }
.project-room h2,.project-room .project-room-notice { margin:0 }
.project-room-header {
  display:flex; align-items:center; justify-content:space-between; gap:12px;
  min-block-size:3rem; padding:0.375rem 0.75rem; box-sizing:border-box;
  border-block-end:1px solid var(--color-border); }
.project-room-header h2 { overflow-wrap:anywhere; font-size:1rem; }
.project-room-header p { color:var(--color-text-muted); font-size:0.8125rem; }
.project-room-header button { flex:none; padding:0.25rem 0.625rem; }
.project-room-history { min-block-size:0; overflow-y:auto; overscroll-behavior-y:contain;
  scrollbar-width:thin; overflow-anchor:none; }
.project-room-history > ol,.project-room-composer { max-inline-size:68rem; margin-inline:auto; }
.project-room-composer { inline-size:100%; box-sizing:border-box; padding:0.375rem clamp(8px,3vw,24px); }
.project-room-history ol { list-style:none; margin-block:0; padding:0.5rem clamp(4px,2vw,20px); }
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

function decode(input: unknown, scope: ProjectRoomAddress): Snapshot {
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

function turnRow(row: Turn, scope: ProjectRoomAddress, now: number) {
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
  return h("li", { key: turn.turn_id, "data-room-turn": turn.turn_id }, [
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
  setup(props, { slots }) {
    const { host, scope } = props;
    const address = { projectId: scope.projectId, roomId: scope.roomId };
    const viewport = scope.viewportKey;
    const cached = viewport && savedViews.get(viewport);
    const snapshot = shallowRef<Snapshot | null>(cached?.snapshot ?? null);
    const turns = shallowRef<readonly Turn[]>(cached?.turns ?? []);
    const before = ref<string | null>(cached?.before ?? null);
    const verified = ref(false);
    const history = ref<HTMLElement | null>(null);
    const issue = ref("");
    const olderIssue = ref("");
    const loadingOlder = ref(false);
    const now = ref(Date.now());
    const lifetime = new AbortController();
    let timer: number | undefined;
    let pending: Promise<void> | undefined;
    let loadedEarlier = cached?.loadedEarlier ?? false;

    function position(): ViewportPosition {
      const scroller = history.value;
      if (!scroller || scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight < 48) {
        return { bottom: true, offset: 0 };
      }
      const top = scroller.getBoundingClientRect().top;
      for (const row of scroller.querySelectorAll<HTMLElement>("[data-room-turn]")) {
        const bounds = row.getBoundingClientRect();
        if (bounds.bottom > top) {
          return { bottom: false, turnId: row.dataset.roomTurn, offset: bounds.top - top };
        }
      }
      return { bottom: false, offset: scroller.scrollTop };
    }

    function restore(saved: ViewportPosition) {
      const scroller = history.value;
      if (!scroller) return;
      if (saved.bottom) {
        scroller.scrollTop = scroller.scrollHeight;
        return;
      }
      const row = saved.turnId && scroller.querySelector<HTMLElement>(
        `[data-room-turn="${CSS.escape(saved.turnId)}"]`,
      );
      if (row) scroller.scrollTop += row.getBoundingClientRect().top - scroller.getBoundingClientRect().top - saved.offset;
      else if (!saved.turnId) scroller.scrollTop = saved.offset;
    }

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
        const saved = position();
        if (!loadedEarlier) before.value = page.next_before;
        snapshot.value = page;
        verified.value = true;
        merge(page.turns);
        issue.value = "";
        await nextTick();
        restore(saved);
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
      if (cached) restore(cached.position);
      unsubscribe = host.connection.subscribe((state) => { if (state === "connected") void refresh(); });
      window.addEventListener("focus", refresh);
      void refresh();
    });
    onBeforeUnmount(() => {
      if (viewport && snapshot.value) {
        savedViews.set(viewport, {
          snapshot: snapshot.value, turns: turns.value, before: before.value,
          loadedEarlier, position: position(),
        });
      }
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
        ...address,
        memberRevision: props.scope.memberRevision,
        readOnly: !verified.value || !current || current.read_only,
        seenRequestIds: new Set(turns.value.flatMap((turn) => turn.client_request_id ? [turn.client_request_id] : [])),
        refresh,
      };
      return h("section", { class: "project-room room-card-surface", "aria-label": "Project Room 聊天" }, [
        h("style", styles + roomCardStyles),
        h("header", { class: "project-room-header" }, [
          h("div", [
            h("h2", current?.title ?? "Room 聊天"),
            props.scope.memberCount !== undefined && h("p", { class: "project-room-notice" }, `${props.scope.memberCount} 位成员`),
            current?.read_only && h("p", { class: "project-room-notice" }, "此 Room 只读。"),
            issue.value && h("p", { class: "project-room-notice", role: "status" }, issue.value),
          ]),
          current && props.scope.openDetails && h("button", {
            type: "button", "aria-haspopup": "dialog", "aria-controls": props.scope.detailsId,
            "aria-expanded": props.scope.detailsOpen, onClick: props.scope.openDetails,
          }, "详情"),
        ]),
        h("div", { class: "project-room-history", ref: history, "data-room-scroll": "",
          role: "region", "aria-label": "聊天记录", tabindex: 0 }, [
          before.value && h("button", { class: "project-room-more", type: "button",
            disabled: loadingOlder.value, onClick: earlier }, "读取更早的轮次"),
          olderIssue.value && h("p", { role: "alert" }, olderIssue.value),
          current && !turns.value.length && h("p", "暂无消息。"),
          h("ol", turns.value.map((row) => turnRow(row, address, now.value))),
        ]),
        current && slots.composer && h("div", { class: "project-room-composer" }, slots.composer(composer)),
      ]);
    };
  },
});
