import type { ObserverHost } from "@ghrah/observer-web/host";
import type { RoomComposerScope } from "../room/composer-slot.ts";
import type { PropType } from "vue";
import { defineComponent, h, onUnmounted, ref, watch } from "vue";
import type { Attempt, Draft } from "./draft.ts";
import { decodeDraft, readDraft, writeDraft } from "./draft.ts";

const CHAT = "/api/room/chat";
const DRAFT = "ghrah.room.default.draft";

const styles = `
.room-composer { display:grid; gap:var(--ghrah-ui-space-text-4, 0.5em); justify-items:start }
.room-composer label { font-weight:600 }
.room-composer textarea { display:block; width:100%; box-sizing:border-box;
  block-size:clamp(3rem,15dvh,5rem); max-block-size:min(35dvh,12rem);
  resize:vertical; border:var(--ghrah-ui-border-width, 1px) solid var(--ghrah-ui-color-border-strong, #aebfb8);
  border-radius:var(--ghrah-ui-radius-md, 0.5rem); font:inherit;
  font-size:var(--ghrah-ui-font-size-body, 0.875rem);
  padding:var(--ghrah-ui-space-text-6, var(--ghrah-ui-space-control-inline, 0.625rem)) }
.room-composer button { color:var(--ghrah-ui-color-on-accent, #fff); background:var(--ghrah-ui-color-accent, #135b49);
  border:0; border-radius:var(--ghrah-ui-radius-md, 0.5rem);
  padding:var(--ghrah-ui-space-text-4, 0.5em) var(--ghrah-ui-space-text-6, 0.75em);
  font:inherit; font-size:var(--ghrah-ui-font-size-body, 0.875rem) }
.room-composer button:disabled { opacity:.5 }
.room-composer p { margin:0; font-size:var(--ghrah-ui-font-size-secondary, 0.8125rem); color:var(--ghrah-ui-color-text-muted, light-dark(#49635b, #a9ada6)) }
`;

function storedDraft(host: ObserverHost): Draft {
  try {
    const saved = readDraft(host, DRAFT);
    return decodeDraft(saved === null ? null : JSON.parse(saved));
  } catch {
    return decodeDraft(null);
  }
}

export default defineComponent({
  props: {
    host: { type: Object as PropType<ObserverHost>, required: true },
    scope: { type: Object as PropType<RoomComposerScope>, required: true },
  },
  setup(props) {
    const saved = storedDraft(props.host);
    const draft = ref(saved.text);
    const attempt = ref<Attempt | null>(saved.attempt);
    const sending = ref(false);
    const notice = ref("");
    const connection = new AbortController();

    watch([draft, attempt], () => {
      try {
        writeDraft(props.host, DRAFT, JSON.stringify({ text: draft.value, attempt: attempt.value }));
      } catch {
        // 当前页面仍可使用输入框。
      }
    }, { flush: "sync" });

    function confirm(id: string) {
      const sent = attempt.value;
      if (sent?.id !== id) return;
      if (draft.value === sent.text) draft.value = "";
      attempt.value = null;
      notice.value = "";
    }

    watch(() => props.scope.snapshot, (snapshot) => {
      const pending = attempt.value;
      if (pending && snapshot?.turns.some((turn) => turn.client_request_id === pending.id)) {
        confirm(pending.id);
      }
    }, { immediate: true });

    async function send(event: Event) {
      event.preventDefault();
      if (sending.value || !draft.value.trim()) return;
      const text = draft.value;
      if (attempt.value?.text !== text) attempt.value = { id: crypto.randomUUID(), text };
      const id = attempt.value.id;
      sending.value = true;
      notice.value = "";
      try {
        await props.host.request(CHAT, "POST", {
          body: { text, client_request_id: id }, signal: connection.signal,
        });
        confirm(id);
      } catch (error) {
        if (connection.signal.aborted) return;
        const code = error instanceof Error && "code" in error ? error.code : undefined;
        if (code === "INVALID_ARGUMENT") {
          notice.value = "消息无效或过长。";
        } else if (code === "IDEMPOTENCY_CONFLICT") {
          notice.value = "该请求已关联其他消息，请编辑后重新发送。";
        } else {
          notice.value = "未确认是否送达。可等待状态更新，或再次发送同一条消息。";
        }
      } finally {
        sending.value = false;
        if (!connection.signal.aborted) void props.scope.refresh();
      }
    }

    onUnmounted(() => connection.abort());

    return () => h("form", { class: "room-composer", onSubmit: send }, [
      h("style", styles),
      h("label", { for: "room-message" }, "消息"),
      h("textarea", {
        id: "room-message",
        value: draft.value,
        onInput: (event: Event) => {
          if (event.currentTarget instanceof HTMLTextAreaElement) {
            draft.value = event.currentTarget.value;
          }
        },
        onKeydown: (event: KeyboardEvent) => {
          if (event.key === "Enter" && !event.shiftKey && !event.isComposing && event.keyCode !== 229) {
            void send(event);
          }
        },
      }),
      h("button", { type: "submit", disabled: sending.value || !draft.value.trim() }, "发送"),
      notice.value && h("p", { role: "alert" }, notice.value),
    ]);
  },
});
