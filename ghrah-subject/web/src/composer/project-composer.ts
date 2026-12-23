import type { RoomBlock } from "../room/attachment-data.ts";
import { attachmentId } from "../room/attachment-data.ts";
import { AttachmentView } from "../room/attachment-view.ts";
import type { ObserverHost } from "@ghrah/observer-web/host";
import type { ProjectComposerScope } from "../room/composer-slot.ts";
import type { PropType } from "vue";
import { computed, defineComponent, h, onMounted, onUnmounted, ref, useId, vModelSelect, watch, withDirectives } from "vue";
import { agentManagerApi } from "../agent-manager-client.ts";
import type { BranchSummary } from "../agent-manager-client.ts";
import { managementApi } from "../api.ts";
import { usePage } from "../controls.ts";
import type { Attempt } from "./draft.ts";
import { decodeDraft, readDraft, writeDraft } from "./draft.ts";
import { MessageInput } from "./message-input.ts";
import { useRoomUploads } from "./room-uploads.ts";

const MEMBERS = "/api/subject/project/room-member-list";
const SEND = "/api/project-room/messages";

interface SendAttempt extends Attempt {
  readonly edited?: boolean;
  readonly recipient: string;
  readonly branch: string;
  readonly attachments: readonly string[];
}

interface Member {
  readonly agent_id: string;
  readonly name: string;
}

function record(input: unknown): input is Record<string, unknown> {
  return typeof input === "object" && input !== null && !Array.isArray(input);
}

function restored(host: ObserverHost, key: string) {
  try {
    const raw: unknown = JSON.parse(readDraft(host, key) ?? "null");
    const draft = decodeDraft(raw);
    const pending = record(raw) ? raw.attempt : null;
    return {
      text: draft.text,
      recipient: record(raw) && typeof raw.recipient === "string" ? raw.recipient : "",
      branch: record(raw) && typeof raw.branch === "string" ? raw.branch : "",
      attempt: draft.attempt && record(pending) && typeof pending.recipient === "string"
        ? { ...draft.attempt, edited: pending.edited === true, recipient: pending.recipient,
            branch: typeof pending.branch === "string" ? pending.branch : "",
            attachments: Array.isArray(pending.attachments) ? pending.attachments.filter(attachmentId) : [],
          } : null,
    };
  } catch {
    return { text: "", recipient: "", branch: "", attempt: null };
  }
}

const sendErrors: Readonly<Record<string, string>> = {
  INVALID_ARGUMENT: "消息无效或过长。",
  TOO_LARGE: "消息超过传输上限，未投递。请缩短正文或改用附件。",
  IDEMPOTENCY_CONFLICT: "该请求已关联其他消息，请编辑后重新发送。",
  ROOM_READ_ONLY: "该 Room 或收件 Agent 当前无法接收新消息。",
  ACCESS_DENIED: "该 Agent 已不是此 Room 的成员。",
  NOT_FOUND: "找不到该 Room 或收件 Agent。",
  BRANCH_NOT_FOUND: "该分支当前无法接收消息，请重新选择。",
};

export default defineComponent({
  props: {
    host: { type: Object as PropType<ObserverHost>, required: true },
    scope: { type: Object as PropType<ProjectComposerScope>, required: true },
    branchSelectionEnabled: Boolean,
    roomName: String,
  },
  setup(props) {
    const { projectId, roomId } = props.scope;
    const address = { project_id: projectId, room_id: roomId };
    const key = `ghrah.project-room.draft:${JSON.stringify([projectId, roomId])}`;
    const saved = restored(props.host, key);
    const uploads = useRoomUploads(props.host, props.scope, key);
    const draft = ref(saved.text);
    const recipient = ref(saved.recipient);
    const branch = ref(saved.branch);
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

    watch(() => props.scope.attachmentsEnabled, (enabled) => {
      if (!enabled) uploads.remove(uploads.items.value.map((item) => item.key));
    }, { immediate: true });

    const member = computed(() => members.value.find((item) => item.agent_id === recipient.value));
    const defaultBranchId = ref<string | null>(null);
    const agentApi = agentManagerApi(managementApi(props.host));
    const branches = usePage<BranchSummary>(async (_cursor, signal) => {
      const target = member.value;
      if (!props.branchSelectionEnabled || !target) return { items: [], next: null, revision: null };
      const result = await agentApi.roomBranches({
        project_id: projectId, agent_id: target.agent_id, room_id: roomId,
      }, signal);
      if (signal.aborted) return { items: [], next: null, revision: null };
      if (result.delivery?.roomId !== roomId) throw new TypeError("Room 投递配置不匹配");
      defaultBranchId.value = result.delivery.defaultBranchId;
      return { items: result.items.filter((item) => !item.archived), next: null, revision: null };
    });

    watch([() => props.branchSelectionEnabled, () => member.value?.agent_id], () => {
      defaultBranchId.value = null;
      branches.data.value = { items: [], next: null, revision: null };
      void branches.read();
    });
    watch(() => props.scope.memberRevision, () => { void branches.read(); });

    watch([draft, recipient, branch], () => {
      if (attempt.value && !attempt.value.edited) attempt.value = { ...attempt.value, edited: true };
    }, { flush: "sync" });

    watch([draft, recipient, branch, attempt], () => {
      try {
        writeDraft(props.host, key, JSON.stringify({
          text: draft.value, recipient: recipient.value, branch: branch.value, attempt: attempt.value,
        }));
      } catch {
        // 当前页面仍可使用输入框。
      }
    }, { flush: "sync" });

    function confirm(id: string) {
      const sent = attempt.value;
      if (sent?.id !== id || lifetime.signal.aborted) return;
      attempt.value = null;
      if (!sent.edited && draft.value === sent.text && recipient.value === sent.recipient && branch.value === sent.branch) {
        draft.value = "";
      }
      uploads.remove(sent.attachments);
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
        const current = earlier ? new Map(members.value.map((member) => [member.agent_id, member])) : new Map<string, Member>();
        let nextCursor = earlier ? cursor.value : null;
        do {
          const input = await props.host.request(MEMBERS, "POST", {
            body: { ...address, cursor: nextCursor }, signal: request.signal,
          });
          if (request.signal.aborted) return;
          if (!record(input) || !Array.isArray(input.items)
              || (input.next_cursor !== null && typeof input.next_cursor !== "string")) {
            throw new TypeError("无法读取 Room 成员");
          }
          for (const member of input.items as unknown[]) {
            if (!record(member) || typeof member.agent_id !== "string" || typeof member.name !== "string"
                || typeof member.active !== "boolean" || typeof member.archived !== "boolean") {
              throw new TypeError("无法读取 Room 成员");
            }
            if (member.active && !member.archived) {
              current.set(member.agent_id, {
                agent_id: member.agent_id, name: member.name,
              });
            }
          }
          nextCursor = input.next_cursor;
        } while (nextCursor && !current.size);
        members.value = [...current.values()];
        cursor.value = nextCursor;
        const first = members.value[0];
        if (!recipient.value && first) recipient.value = first.agent_id;
      } catch {
        if (request.signal.aborted) return;
        members.value = [];
        cursor.value = null;
        membersIssue.value = "暂时无法读取收件 Agent。";
      } finally {
        if (memberRequest === request) loading.value = false;
      }
    }

    watch(() => props.scope.memberRevision, () => { void readMembers(); });

    function canSend() {
      const items = uploads.items.value;
      return !props.scope.readOnly && !loading.value && !sending.value
        && (draft.value.trim().length > 0 || items.length > 0)
        && (!items.length || props.scope.attachmentsEnabled === true)
        && items.every((item) => item.status === "ready")
        && !!member.value
        && (!branch.value || (props.branchSelectionEnabled && !!explicitTarget.value));
    }

    async function send() {
      if (!canSend()) return;
      const text = draft.value;
      const agent_id = recipient.value;
      const branch_id = branch.value;
      const ready = props.scope.attachmentsEnabled ? uploads.ready() : [];
      const attachments = ready.map(({ attachment_id }) => attachment_id);
      if (attempt.value?.text !== text || attempt.value.recipient !== agent_id || attempt.value.branch !== branch_id
          || JSON.stringify(attempt.value.attachments) !== JSON.stringify(attachments)) {
        attempt.value = { id: crypto.randomUUID(), text, recipient: agent_id, branch: branch_id, attachments };
      }
      const blocks: RoomBlock[] = [
        ...(text.trim() ? [{ type: "text" as const, text }] : []),
        ...ready.map(({ attachment_id, mime }) => ({
          type: mime.startsWith("image/") ? "image" as const : "file" as const, attachment_id,
        })),
      ];
      // 用户明确重试同一内容时仍沿用原号，从这次提交重新追踪编辑。
      if (attempt.value.edited) attempt.value = { ...attempt.value, edited: false };
      const id = attempt.value.id;
      sending.value = true;
      notice.value = "";
      try {
        const receipt = await props.host.request(SEND, "POST", {
          body: { ...address, agent_id, client_request_id: id, ...(branch_id ? { branch_id } : {}),
            ...(ready.length ? { blocks } : { text }) },
          signal: lifetime.signal,
        });
        if (lifetime.signal.aborted || attempt.value?.id !== id) return;
        if (!record(receipt) || receipt.client_request_id !== id || typeof receipt.message_id !== "string"
            || !Array.isArray(receipt.deliveries) || receipt.deliveries.length !== 1
            || !receipt.deliveries.some((delivery: unknown) => record(delivery)
              && delivery.agent_id === agent_id && (!branch_id || delivery.branch_id === branch_id)
              && typeof delivery.delivery_id === "string"
              && (delivery.turn_id === null || typeof delivery.turn_id === "string"))) {
          throw new TypeError("无法确认 Room 投递回执");
        }
        const target = receipt.branch_head;
        if (!record(target) || typeof target.branch_id !== "string"
            || typeof target.head_node_id !== "string" || !target.head_node_id
            || !receipt.deliveries.some((delivery: unknown) => record(delivery)
              && delivery.branch_id === target.branch_id)) {
          throw new TypeError("无法核对 Core 返回的投递链头");
        }
        if (recipient.value === agent_id) {
          const directory = branches.data.value;
          branches.data.value = { ...directory, items: directory.items.map((item) =>
            item.branch_id === target.branch_id ? { ...item, head_node_id: target.head_node_id as string } : item) };
        }
        confirm(id);
      } catch (error) {
        if (lifetime.signal.aborted || attempt.value?.id !== id) return;
        const code = error instanceof Error && "code" in error && typeof error.code === "string" ? error.code : "";
        notice.value = Object.hasOwn(sendErrors, code) ? sendErrors[code]!
          : "投递结果待确认，可再次发送同一条消息。";
        if (["ROOM_READ_ONLY", "ACCESS_DENIED", "NOT_FOUND"].includes(code)) void readMembers();
        if (code === "BRANCH_NOT_FOUND") void branches.read();
      } finally {
        sending.value = false;
        if (!lifetime.signal.aborted) void props.scope.refresh();
      }
    }

    let withdraw: (() => void) | undefined;
    onMounted(() => {
      void readMembers();
      withdraw = props.host.offer?.({
        get title() { return props.roomName || "Room"; },
        appendQuote(text) {
          if (lifetime.signal.aborted || !props.host.borrowed || props.scope.readOnly || sending.value
            || attempt.value || props.scope.projectId !== projectId || props.scope.roomId !== roomId) return false;
          const quote = text.split(/\r?\n/).map(line => "> " + line).join("\n");
          draft.value += (draft.value ? "\n\n" : "") + quote;
          return true;
        },
      });
    });
    onUnmounted(() => {
      withdraw?.();
      lifetime.abort();
      memberRequest?.abort();
    });

    const defaultTarget = computed(() => {
      const targets = branches.data.value.items;
      return targets.find((item) => item.branch_id === defaultBranchId.value);
    });
    const explicitTarget = computed(() =>
      branches.data.value.items.find((item) => item.branch_id === branch.value));

    return () => h(MessageInput, {
      text: draft.value, readOnly: props.scope.readOnly, sending: sending.value,
      canSend: canSend(), updateText: (text) => { draft.value = text; }, send,
      addFiles: props.scope.attachmentsEnabled ? uploads.add : undefined,
    }, {
      attachments: () => !props.scope.attachmentsEnabled || uploads.items.value.length === 0 ? null : h("div", {
        class: "room-draft-attachments", "aria-label": "附件草稿", role: "region",
      }, uploads.items.value.map((item) => h("div", { class: "room-draft-attachment", key: item.key }, [
        item.attachment?.mime.startsWith("image/") && h(AttachmentView, {
          host: props.host, scope: props.scope, attachmentId: item.attachment.attachment_id,
          metadata: item.attachment, image: true, draft: true,
        }),
        h("span", item.filename),
        item.status === "uploading" && h("progress", { value: item.progress, max: 1, "aria-label": "附件上传进度" }),
        item.error && h("p", { role: "alert" }, item.error),
        item.status === "failed" && h("button", {
          type: "button", disabled: props.scope.readOnly, onClick: () => uploads.upload(item),
        }, "重试上传"),
        h("button", { type: "button", class: "room-message-input-icon", onClick: () => uploads.remove([item.key]),
          "aria-label": `移除附件 ${item.filename}`, title: `移除附件 ${item.filename}` }, "×"),
      ]))),
      tools: () => h("div", { class: "pc-target" }, [
        h("label", { for: `${label}-recipient` }, "收件 Agent"),
        withDirectives(h("select", {
          id: `${label}-recipient`, disabled: props.scope.readOnly || sending.value,
          "onUpdate:modelValue": (value: string) => {
            if (recipient.value === value) return;
            recipient.value = value;
            branch.value = "";
            notice.value = "";
          },
        }, [
          h("option", { value: "", disabled: true }, "选择成员"),
          ...members.value.map((member) => h("option", { key: member.agent_id, value: member.agent_id }, member.name)),
        ]), [[vModelSelect, recipient.value]]),
        (props.branchSelectionEnabled || !!branch.value) && member.value && [
          h("label", { for: `${label}-branch` }, "目标分支"),
          withDirectives(h("select", {
            id: `${label}-branch`, disabled: props.scope.readOnly || sending.value,
            "aria-busy": branches.loading.value,
            onFocus: () => { if (!branches.loading.value) void branches.read(); },
            "onUpdate:modelValue": (value: string) => {
              branch.value = value;
              notice.value = "";
            },
          }, [
            h("option", { value: "" }, defaultTarget.value ? `Room 默认（${defaultTarget.value.name}）` : "Room 默认"),
            ...branches.data.value.items.map((item) => h("option", { key: item.branch_id, value: item.branch_id }, item.name)),
            branch.value && !explicitTarget.value && h("option", { value: branch.value, disabled: true },
              branches.loading.value ? "正在读取所选分支…" : "所选分支暂不可用"),
          ]), [[vModelSelect, branch.value]]),
          branches.error.value && h("button", { type: "button", onClick: () => branches.read() }, "重试读取分支"),
        ],
        cursor.value && h("button", { type: "button", disabled: loading.value,
          onClick: () => readMembers(true) }, "更多成员"),
        membersIssue.value && h("button", { type: "button", disabled: loading.value,
          onClick: () => readMembers() }, "重试读取成员"),
        !loading.value && !membersIssue.value && !members.value.length && !cursor.value && h("p", "暂无收件成员。"),
      ]),
      status: () => [
        uploads.issue.value && h("p", { role: "alert" }, uploads.issue.value),
        membersIssue.value && h("p", { role: "alert" }, membersIssue.value),
        branches.error.value && h("p", { role: "alert" }, "暂时无法读取目标分支。"),
        notice.value && h("p", { role: "alert" }, notice.value),
      ],
    });
  },
});
