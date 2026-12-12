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
  MODEL_CONFIGURATION_REQUIRED: "请在模型配置中添加或修复当前端点，再发送消息",
  REPLY_TOO_LARGE: "模型回复超过当前显示限制",
};

const styles = `
.room-chat { --room-gutter:clamp(8px,2dvh,24px); display:grid; gap:clamp(8px,2dvh,16px);
  grid-template-rows:auto minmax(0,1fr); background:var(--ghrah-ui-color-surface, light-dark(#fff, #171a18)); color:var(--ghrah-ui-color-text, light-dark(#152320, #ecede8));
  border:var(--ghrah-ui-border-width, 1px) solid var(--ghrah-ui-color-border, light-dark(#dee8e5, #2b302c));
  border-radius:var(--ghrah-ui-radius-lg, 0.75rem); box-sizing:border-box;
  padding:clamp(8px,3dvh,32px) clamp(12px,4vw,32px);
  block-size:calc(100% - 2 * var(--room-gutter)); inline-size:calc(100% - 2 * var(--room-gutter));
  max-inline-size:62rem; margin:var(--room-gutter) auto; color-scheme:var(--ghrah-ui-color-scheme, light dark);
  font-family:var(--ghrah-ui-font-family, system-ui, sans-serif) }
.room-chat h2,.room-chat p { margin:0 }
.room-chat h2 { font-size:var(--ghrah-ui-font-size-page-title, 1.25rem); line-height:var(--ghrah-ui-line-height-title, 1.25) }
.room-chat .room-history { overflow-y:auto; overscroll-behavior-y:contain }
.room-chat .room-turn { display:grid; gap:10px; padding:var(--ghrah-ui-space-3, 0.75rem) 0;
  border-bottom:var(--ghrah-ui-border-width, 1px) solid var(--ghrah-ui-color-border, light-dark(#e5ece9, #2b302c)) }
.room-chat .room-message { white-space:pre-wrap; overflow-wrap:anywhere }
.room-chat .room-who { font-size:var(--ghrah-ui-font-size-secondary, 0.8125rem); font-weight:600;
  color:var(--ghrah-ui-color-text-muted, light-dark(#49635b, #a9ada6)); margin-bottom:var(--ghrah-ui-space-text-2, 0.25em) }
.room-chat .room-state { font-size:var(--ghrah-ui-font-size-body, 0.875rem); color:var(--ghrah-ui-color-text-muted, light-dark(#49635b, #a9ada6)) }
.room-chat details { margin-block-start:0.5em }
.room-chat summary { cursor:pointer }
.room-chat details[open] { max-block-size:45vh; overflow:auto }
`;

function turnRow(turn: ChatTurn, agent: string) {
  const message = (id: string, author: string, text: string) => h("div", { key: id }, [
    h("p", { class: "room-who" }, author), h("p", { class: "room-message" }, text),
  ]);
  const failure = turn.error !== null && Object.hasOwn(FAILURES, turn.error)
    ? FAILURES[turn.error] : undefined;
  const detail = failure === undefined ? "" : `：${failure}`;
  return h("article", { key: turn.delivery_id ?? turn.message_id, class: "room-turn" }, [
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
          slots.connections && h("details", [
            h("summary", "模型配置"),
            current?.model_endpoint && h("p", { class: "room-state" }, ["本 Room 使用端点 ", h("code", current.model_endpoint)]),
            slots.connections(),
          ]),
        ]),
        h("div", { class: "room-history", role: "log", "aria-label": "对话记录", tabindex: 0 }, history),
        slots.composer?.(scope),
      ]);
    };
  },
});
