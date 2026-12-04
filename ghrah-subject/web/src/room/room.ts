import type { ObserverHost } from "@ghrah/observer-web/host";
import type { PropType } from "vue";
import { defineComponent, h, onMounted, onUnmounted, ref } from "vue";
import type { ChatSnapshot, ChatTurn, PendingState } from "./chat-data.ts";
import { decodeSnapshot } from "./chat-data.ts";
import type { RoomComposerScope } from "./composer-slot.ts";

const CHAT = "/api/room/chat";
const TURN_LABEL: Record<PendingState, string> = {
  queued: "已受理",
  running: "正在生成回复",
  interrupted: "回复已中断",
  failed: "回复失败",
};
const FAILURES: Readonly<Record<string, string>> = {
  MODEL_TIMEOUT: "模型请求超时",
  MODEL_RATE_LIMITED: "模型端点暂时限流",
  MODEL_ACCESS_DENIED: "模型端点拒绝访问",
  REPLY_TOO_LARGE: "模型回复超过当前显示限制",
};

const styles = `
.room-chat { --room-gutter:clamp(8px,2dvh,24px); display:grid; gap:clamp(8px,2dvh,16px);
  grid-template-rows:auto minmax(0,1fr); background:#fff; color:#152320;
  border:1px solid #dee8e5; border-radius:12px; box-sizing:border-box;
  padding:clamp(8px,3dvh,32px) clamp(12px,4vw,32px);
  block-size:calc(100% - 2 * var(--room-gutter)); inline-size:calc(100% - 2 * var(--room-gutter));
  max-inline-size:62rem; margin:var(--room-gutter) auto; font-family:system-ui,sans-serif }
.room-chat h2,.room-chat p { margin:0 }
.room-chat .room-history { overflow-y:auto; overscroll-behavior-y:contain }
.room-chat .room-turn { display:grid; gap:10px; padding:12px 0; border-bottom:1px solid #e5ece9 }
.room-chat .room-message { white-space:pre-wrap; overflow-wrap:anywhere }
.room-chat .room-who { font-size:.82rem; font-weight:600; color:#49635b; margin-bottom:4px }
.room-chat .room-state { font-size:.88rem; color:#49635b }
`;

function turnRow(turn: ChatTurn, agent: string) {
  const message = (id: string, author: string, text: string) => h("div", { key: id }, [
    h("p", { class: "room-who" }, author), h("p", { class: "room-message" }, text),
  ]);
  const failure = turn.error !== null && Object.hasOwn(FAILURES, turn.error)
    ? FAILURES[turn.error] : undefined;
  const detail = failure === undefined ? "" : `：${failure}`;
  return h("article", { key: turn.turn_id, class: "room-turn" }, [
    message(turn.message_id, "你", turn.text),
    turn.state === "completed"
      ? message(turn.reply_id, agent, turn.reply)
      : h("p", { class: "room-state", role: "status" }, TURN_LABEL[turn.state] + detail),
  ]);
}

export default defineComponent({
  props: { host: { type: Object as PropType<ObserverHost>, required: true } },
  setup({ host }, { slots }) {
    const snapshot = ref<ChatSnapshot | null>(null);
    const disconnected = ref(false);
    const connection = new AbortController();
    let timer: number | undefined;
    let refreshing = false;

    async function refresh() {
      if (refreshing || connection.signal.aborted) return;
      clearTimeout(timer);
      refreshing = true;
      try {
        snapshot.value = decodeSnapshot(await host.request(CHAT, "GET", { signal: connection.signal }));
        disconnected.value = false;
      } catch {
        disconnected.value = true;
      } finally {
        refreshing = false;
        if (!connection.signal.aborted) {
          const pending = snapshot.value?.turns.some((turn) => ["queued", "running"].includes(turn.state));
          timer = window.setTimeout(refresh, pending ? 300 : 1500);
        }
      }
    }

    onMounted(() => {
      window.addEventListener("focus", refresh);
      void refresh();
    });
    onUnmounted(() => {
      window.removeEventListener("focus", refresh);
      connection.abort();
      clearTimeout(timer);
    });

    return () => {
      const current = snapshot.value;
      const history = current?.turns.map((turn) => turnRow(turn, current.agent_name)) ?? [];
      const scope: RoomComposerScope = { snapshot: current, refresh };
      return h("section", { class: "room-chat", "aria-label": "对话" }, [
        h("style", styles),
        h("header", [
          h("h2", current?.agent_name ?? "对话"),
          disconnected.value && h("p", { role: "status", class: "room-state" }, "Agent 暂不可用，正在重连。"),
        ]),
        h("div", { class: "room-history", role: "log", "aria-label": "对话记录", tabindex: 0 }, history),
        slots.composer?.(scope),
      ]);
    };
  },
});
