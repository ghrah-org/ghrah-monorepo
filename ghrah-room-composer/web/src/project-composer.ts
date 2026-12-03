import type { ObserverHost } from "@ghrah/observer-web/host";
import type { ProjectComposerScope } from "@ghrah/room-web/composer-slot";
import type { PropType } from "vue";
import { defineComponent, h, onMounted, onUnmounted, ref, useId, watch } from "vue";
import type { Attempt } from "./draft.ts";
import { decodeDraft } from "./draft.ts";

const MEMBERS = "/api/subject/project/room-member-list";
const SEND = "/api/project-room/messages";

interface SendAttempt extends Attempt {
  readonly recipient: string;
}

interface Member {
  readonly agent_id: string;
  readonly name: string;
}

const styles = `
.project-composer { display:grid; gap:6px; min-inline-size:0; }
.project-composer .pc-target { display:flex; align-items:center; gap:8px; flex-wrap:wrap; }
.project-composer textarea { box-sizing:border-box; inline-size:100%; min-block-size:2.5rem;
  block-size:clamp(2.5rem,10dvh,5rem); max-block-size:25dvh; resize:vertical;
  font:inherit; padding:8px; border:1px solid var(--chrome-border, #aebfb8); border-radius:6px; }
.project-composer label { font-weight:600; }
.project-composer p { margin:0; }
.project-composer button[type="submit"] { justify-self:end; }
`;

function record(input: unknown): input is Record<string, unknown> {
  return typeof input === "object" && input !== null && !Array.isArray(input);
}

function restored(key: string) {
  try {
    const raw: unknown = JSON.parse(sessionStorage.getItem(key) ?? "null");
    const draft = decodeDraft(raw);
    const pending = record(raw) ? raw.attempt : null;
    return {
      text: draft.text,
      recipient: record(raw) && typeof raw.recipient === "string" ? raw.recipient : "",
      attempt: draft.attempt && record(pending) && typeof pending.recipient === "string"
        ? { ...draft.attempt, recipient: pending.recipient } : null,
    };
  } catch {
    return { text: "", recipient: "", attempt: null };
  }
}

const sendErrors: Readonly<Record<string, string>> = {
  INVALID_ARGUMENT: "消息无效或过长。",
  IDEMPOTENCY_CONFLICT: "该请求已关联其他消息，请编辑后重新发送。",
  ROOM_READ_ONLY: "该 Room 或收件 Agent 当前无法接收新消息。",
  ACCESS_DENIED: "该 Agent 已不是此 Room 的成员。",
  NOT_FOUND: "找不到该 Room 或收件 Agent。",
};

export default defineComponent({
  props: {
    host: { type: Object as PropType<ObserverHost>, required: true },
    scope: { type: Object as PropType<ProjectComposerScope>, required: true },
  },
  setup(props) {
    const { projectId, roomId } = props.scope;
    const address = { project_id: projectId, room_id: roomId };
    const key = `ghrah.project-room.draft:${JSON.stringify([projectId, roomId])}`;
    const saved = restored(key);
    const draft = ref(saved.text);
    const recipient = ref(saved.recipient);
    const attempt = ref<SendAttempt | null>(saved.attempt);
    const members = ref<Member[]>([]);
    const membersIssue = ref("");
    const cursor = ref<string | null>(null);
    const loading = ref(false);
    const sending = ref(false);
    const notice = ref("");
    const lifetime = new AbortController();
    const label = useId();
    let memberRequest: AbortController | undefined;

    watch([draft, recipient, attempt], () => {
      try {
        sessionStorage.setItem(key, JSON.stringify({
          text: draft.value, recipient: recipient.value, attempt: attempt.value,
        }));
      } catch {
        // 当前页面仍可使用输入框。
      }
    }, { flush: "sync" });

    function confirm(id: string) {
      const sent = attempt.value;
      if (sent?.id !== id) return;
      if (draft.value === sent.text && recipient.value === sent.recipient) draft.value = "";
      attempt.value = null;
      notice.value = "";
    }

    watch(() => props.scope.seenRequestIds, (seen) => {
      const id = attempt.value?.id;
      if (id && seen.has(id)) confirm(id);
    }, { immediate: true });

    async function readMembers(earlier = false) {
      if (lifetime.signal.aborted || (earlier && loading.value)) return;
      memberRequest?.abort();
      const request = new AbortController();
      memberRequest = request;
      loading.value = true;
      membersIssue.value = "";
      try {
        const input = await props.host.request(MEMBERS, "POST", {
          body: { ...address, cursor: earlier ? cursor.value : null }, signal: request.signal,
        });
        if (!record(input) || !Array.isArray(input.items)
            || (input.next_cursor !== null && typeof input.next_cursor !== "string")) {
          throw new TypeError("无法读取 Room 成员");
        }
        const current = earlier ? new Map(members.value.map((member) => [member.agent_id, member])) : new Map<string, Member>();
        for (const member of input.items as unknown[]) {
          if (!record(member) || typeof member.agent_id !== "string" || typeof member.name !== "string"
              || typeof member.active !== "boolean" || typeof member.archived !== "boolean") {
            throw new TypeError("无法读取 Room 成员");
          }
          if (member.active && !member.archived) {
            current.set(member.agent_id, { agent_id: member.agent_id, name: member.name });
          }
        }
        if (request.signal.aborted) return;
        members.value = [...current.values()];
        cursor.value = input.next_cursor;
      } catch {
        if (!request.signal.aborted) membersIssue.value = "暂时无法读取收件 Agent。";
      } finally {
        if (memberRequest === request) loading.value = false;
      }
    }

    watch(() => props.scope.memberRevision, () => { void readMembers(); });

    function canSend() {
      return !props.scope.readOnly && !loading.value && !sending.value && draft.value.trim().length > 0
        && members.value.some((member) => member.agent_id === recipient.value);
    }

    async function send(event: Event) {
      event.preventDefault();
      if (!canSend()) return;
      const text = draft.value;
      const agent_id = recipient.value;
      if (attempt.value?.text !== text || attempt.value.recipient !== agent_id) {
        attempt.value = { id: crypto.randomUUID(), text, recipient: agent_id };
      }
      const id = attempt.value.id;
      sending.value = true;
      notice.value = "";
      try {
        const receipt = await props.host.request(SEND, "POST", {
          body: { ...address, agent_id, text, client_request_id: id }, signal: lifetime.signal,
        });
        if (!record(receipt) || receipt.client_request_id !== id || typeof receipt.message_id !== "string"
            || !Array.isArray(receipt.deliveries) || receipt.deliveries.length !== 1
            || !receipt.deliveries.some((delivery: unknown) => record(delivery)
              && delivery.agent_id === agent_id && typeof delivery.turn_id === "string")) {
          throw new TypeError("无法确认 Room 投递回执");
        }
        confirm(id);
      } catch (error) {
        if (lifetime.signal.aborted || attempt.value?.id !== id) return;
        const code = error instanceof Error && "code" in error && typeof error.code === "string" ? error.code : "";
        notice.value = Object.hasOwn(sendErrors, code) ? sendErrors[code]!
          : "投递结果待确认，可再次发送同一条消息。";
        if (["ROOM_READ_ONLY", "ACCESS_DENIED", "NOT_FOUND"].includes(code)) void readMembers();
      } finally {
        sending.value = false;
        if (!lifetime.signal.aborted) void props.scope.refresh();
      }
    }

    onMounted(() => { void readMembers(); });
    onUnmounted(() => {
      lifetime.abort();
      memberRequest?.abort();
    });

    return () => h("form", { class: "project-composer", onSubmit: send }, [
      h("style", styles),
      h("div", { class: "pc-target" }, [
        h("label", { for: `${label}-recipient` }, "收件 Agent"),
        h("select", {
          id: `${label}-recipient`, value: recipient.value, disabled: props.scope.readOnly,
          onChange: (event: Event) => {
            if (event.currentTarget instanceof HTMLSelectElement) recipient.value = event.currentTarget.value;
          },
        }, [
          h("option", { value: "", disabled: true }, "选择成员"),
          ...members.value.map((member) => h("option", { key: member.agent_id, value: member.agent_id }, member.name)),
        ]),
        cursor.value && h("button", { type: "button", disabled: loading.value,
          onClick: () => readMembers(true) }, "更多成员"),
        membersIssue.value && h("button", { type: "button", disabled: loading.value,
          onClick: () => readMembers() }, "重试读取成员"),
        !loading.value && !membersIssue.value && !members.value.length && !cursor.value && h("p", "暂无收件成员。"),
      ]),
      membersIssue.value && h("p", { role: "alert" }, membersIssue.value),
      h("label", { for: `${label}-message` }, "消息"),
      h("textarea", {
        id: `${label}-message`, value: draft.value, disabled: props.scope.readOnly,
        onInput: (event: Event) => {
          if (event.currentTarget instanceof HTMLTextAreaElement) draft.value = event.currentTarget.value;
        },
        onKeydown: (event: KeyboardEvent) => {
          if (event.key === "Enter" && !event.shiftKey && !event.isComposing && event.keyCode !== 229) void send(event);
        },
      }),
      notice.value && h("p", { role: "alert" }, notice.value),
      h("button", { type: "submit", disabled: !canSend() }, sending.value ? "发送中" : "发送"),
    ]);
  },
});
