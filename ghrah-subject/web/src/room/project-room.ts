import type { ObserverHost } from "@ghrah/observer-web/host";
import type { PropType } from "vue";
import {
  Teleport, defineComponent, h, nextTick, onBeforeUnmount, onMounted, onUnmounted, ref, shallowRef, useId,
} from "vue";
import { managementApi } from "../api.ts";
import type { ProjectComposerScope, ProjectRoomAddress, ProjectRoomScope } from "./composer-slot.ts";
import { object } from "./attachment-data.ts";
import { AttachmentView } from "./attachment-view.ts";
import { formatClock } from "./card/model.ts";
import { useConversationWidth } from "./conversation-width.ts";
import type { ApprovalAnswer, AskAnswer, HumanInput } from "./human-input-data.ts";
import { HumanInputForm } from "./human-input-form.ts";
import { WorkspaceApproval } from "./workspace-approval.ts";
import { projectRoomStyles } from "./project-room-styles.ts";
import type { ViewportPosition } from "./room-viewport.ts";
import { useRoomViewport } from "./room-viewport.ts";
import { readTurnDetail } from "./room-turn-detail.ts";
import { RoomCard, roomCardStyles } from "./room-card.ts";
import type { ActionNode, RoomActivity, TranscriptEntryView, TurnCardView } from "./room-card.ts";
import type { TurnData } from "./turn-data.ts";
import { isTurnControlTarget, isTurnData, sameTurn, turnSequence, turnStateLabels } from "./turn-data.ts";
import { TurnControls, turnControlErrors } from "./turn-controls.ts";

const TRANSCRIPT = "/api/project-room/transcript";
interface Turn extends TurnData {
  readonly agent_name: string;
}

interface Snapshot {
  readonly project_id: string;
  readonly room_id: string;
  readonly title: string;
  readonly read_only: boolean;
  readonly attachments_enabled?: boolean;
  readonly human_input_enabled?: boolean;
  readonly turns: readonly Turn[];
  readonly next_before: string | null;
  readonly archive_through: string;
}

interface RoomView {
  readonly snapshot: Snapshot;
  readonly turns: readonly Turn[];
  readonly before: string | null;
  readonly loadedEarlier: boolean;
  readonly position: ViewportPosition;
}

const savedViews = new WeakMap<object, RoomView>();

function isTurn(input: unknown): input is Turn {
  return object(input) && typeof input.agent_name === "string" && isTurnData(input)
    && (input.state !== "completed" || input.reply !== null || Boolean(input.position));
}

function decode(input: unknown, scope: ProjectRoomAddress): Snapshot {
  if (!object(input) || input.project_id !== scope.projectId || input.room_id !== scope.roomId
      || typeof input.title !== "string" || typeof input.read_only !== "boolean"
      || !Array.isArray(input.turns) || !input.turns.every((row) => isTurn(row) && row.room_id === scope.roomId)
      || (input.next_before !== null && !turnSequence(input.next_before))
      || (input.archive_through !== undefined && input.archive_through !== "0"
          && !turnSequence(input.archive_through))) {
    throw new TypeError("无法读取 Project Room 轮次");
  }
  return {
    project_id: scope.projectId, room_id: scope.roomId, title: input.title,
    read_only: input.read_only, attachments_enabled: input.attachments_enabled === true,
    human_input_enabled: input.human_input_enabled === true,
    turns: input.turns, next_before: input.next_before,
    archive_through: typeof input.archive_through === "string" ? input.archive_through : "0",
  };
}

function active(turn: Turn) {
  return ["pending", "processing", "pausing", "resume_queued"].includes(turn.state);
}

function entry(
  entry_id: string, author: string, author_type: "human" | "agent", content: string, timestamp: number,
): TranscriptEntryView {
  return { entry_id, author, author_type, content, timestamp, targets: [], deliveries: [] };
}

const attachmentErrors: Readonly<Record<string, string>> = {
  MODEL_IMAGE_UNSUPPORTED: "当前模型不支持图像输入",
  MODEL_FILE_UNSUPPORTED: "当前模型只能读取不超过 64 KiB 的 UTF-8 文本附件",
  MODEL_ATTACHMENT_UNSUPPORTED: "当前模型运行方式不支持附件",
  MODEL_ATTACHMENT_UNAVAILABLE: "附件读取失败",
};

const toolErrors: Readonly<Record<string, string>> = {
  ABILITY_DENIED: "工具授权不可用",
  ACCESS_DENIED: "路径或工具授权不可用",
  APPROVAL_DENIED: "审批已拒绝",
  APPROVAL_EXPIRED: "审批已到期",
  INVALID_TOOL_ARGUMENTS: "工具参数无效",
  TOOL_INTERRUPTED: "工具调用中断",
  TOOL_EFFECT_UNKNOWN: "工具执行结果待确认",
  WORKSPACE_PLAN_CHANGED: "执行计划已改变",
};

function turnRow(
  row: Turn, scope: ProjectRoomAddress, now: number, host: ObserverHost, attachmentsEnabled: boolean,
  controls: ReturnType<typeof h> | null, humanInput: ReturnType<typeof h> | null,
  detail: ReturnType<typeof h> | null,
) {
  const submitted = Date.parse(row.submitted_at ?? "");
  const started = Date.parse(row.started_at ?? "");
  const finished = Date.parse(row.finished_at ?? "");
  const opener = entry(row.message_id, "你", "human", row.text, submitted);
  const time = row.submitted_at ? formatClock(row.submitted_at, "zh-CN") : "";
  const address = { key: row.delivery_id, "data-room-delivery": row.delivery_id, "data-room-turn": row.turn_id };
  const content = [
    h("article", {
      class: "room-message-row project-room-opener",
      "data-room-item": "", "data-entry-id": row.message_id, "data-message-id": row.message_id,
    }, [
      h("span", { class: "room-message-avatar", "aria-hidden": "true" }, "你"),
      h("div", { class: "project-room-opener-body" }, [
        h("div", { class: "project-room-opener-meta" }, [
          h("strong", "你"),
          time && h("time", { datetime: row.submitted_at }, time),
        ]),
        row.blocks?.length ? row.blocks.map((block, index) => block.type === "text"
          ? h("p", { class: "project-room-opener-text", key: index }, block.text)
          : attachmentsEnabled && h(AttachmentView, { host, scope, attachmentId: block.attachment_id,
              image: block.type === "image", key: block.attachment_id + ":" + index }))
          : h("p", { class: "project-room-opener-text" }, row.text),
      ]),
    ]),
    detail,
  ];
  if (!row.turn_id || row.position) {
    const label = row.position ? "已补充到本轮" : row.error
      ? turnControlErrors[row.error] ?? row.error : turnStateLabels[row.state];
    return h("li", address, [...content,
      h("p", { class: "project-room-turn-status", role: "status" }, row.agent_name + " · " + label),
    ]);
  }
  const reply = row.reply && entry(row.reply.message_id, row.agent_name, "agent", row.reply.text, finished);
  const status = row.state === "paused" && row.error === "WAITING_HUMAN_INPUT" ? "waiting_human_input"
    : active(row) || row.state === "paused" ? "open"
    : row.state === "completed" ? "closed"
    : row.state === "failed" ? "failed"
    : row.error === "TURN_ABORTED" ? "aborted" : "interrupted";
  const nodes: ActionNode[] = (row.tool_calls ?? []).map((call) => ({
    id: call.call_id,
    metadata: {
      node_kind: "managed_tool",
      status: call.state,
      error: call.error && (toolErrors[call.error] ?? call.error),
    },
    ability_names: [call.name],
    messages_delta: [],
    action_results: [],
  }));
  const turn: TurnCardView = {
    turn_id: row.turn_id, agent_name: row.agent_name, branch_id: row.branch_id,
    status, turn_index: Number(row.sequence), opened_at: row.submitted_at ?? "",
    abort_reason: row.error && (attachmentErrors[row.error] ?? turnControlErrors[row.error] ?? row.error), stats: {
      node_count: nodes.length, steps: nodes.length,
      duration_ms: Number.isFinite(finished - started) ? Math.max(0, finished - started) : null,
      token_input: null, token_output: null, cache_hit_rate: null,
    },
  };
  const activity: RoomActivity | undefined = row.state === "pending" || row.state === "processing" ? {
    phase: row.state === "pending" ? "queued" : "generating",
    startedAt: Number.isFinite(started) ? started : submitted, steps: nodes.length,
  } : undefined;
  return h("li", address, [...content,
    h(RoomCard, {
      ...scope, turn, opener, replies: reply ? [reply] : [], activity, now,
      detail: { turn, nodes },
    }, {
      ...(humanInput ? { waits: () => humanInput } : {}),
      turnControls: () => [
        status !== "waiting_human_input" && ["pausing", "paused", "resume_queued"].includes(row.state) && h("p", {
          class: "project-room-turn-status", role: "status",
        }, [turnStateLabels[row.state], row.error ? " · " + (turnControlErrors[row.error] ?? row.error) : ""]),
        controls,
      ],
    }),
  ]);
}

export default defineComponent({
  props: {
    host: { type: Object as PropType<ObserverHost>, required: true },
    scope: { type: Object as PropType<ProjectRoomScope>, required: true },
    historyArchiveTarget: Object as PropType<HTMLElement | null>,
  },
  setup(props, { slots }) {
    const { host, scope } = props;
    const api = managementApi(host);
    const address = { projectId: scope.projectId, roomId: scope.roomId };
    const viewport = scope.viewportKey;
    const prior = viewport && savedViews.get(viewport);
    const cached = prior?.snapshot.project_id === address.projectId && prior.snapshot.room_id === address.roomId
      ? prior : undefined;
    const snapshot = shallowRef<Snapshot | null>(cached?.snapshot ?? null);
    const turns = shallowRef<readonly Turn[]>(cached?.turns ?? []);
    const before = ref<string | null>(cached?.before ?? null);
    const verified = ref(false);
    const history = ref<HTMLElement | null>(null);
    const flow = ref<HTMLElement | null>(null);
    const historyId = useId();
    const { position, restore, onScroll, resize } = useRoomViewport(history);
    const column = useConversationWidth(flow, resize);
    const issue = ref("");
    const olderIssue = ref("");
    const loadingDetails = ref<ReadonlySet<string>>(new Set());
    const detailErrors = ref<ReadonlySet<string>>(new Set());
    const expandedDetails = new Set<string>();
    const loadingOlder = ref(false);
    const archivingHistory = ref(false);
    const archiveStatus = ref("");
    const archiveFailed = ref(false);
    const now = ref(Date.now());
    const lifetime = new AbortController();
    let timer: number | undefined;
    let pending: Promise<void> | undefined;
    let loadedEarlier = cached?.loadedEarlier ?? false;
    let oldTurnCursor = 0;
    let accessVersion = 0;

    function revoke(error: unknown) {
      if (!object(error) || (error.code !== "ACCESS_DENIED" && error.code !== "NOT_FOUND")) return false;
      accessVersion++;
      verified.value = false;
      snapshot.value = null;
      turns.value = [];
      before.value = null;
      loadedEarlier = false;
      expandedDetails.clear();
      detailErrors.value = new Set();
      archiveStatus.value = "";
      olderIssue.value = "";
      if (viewport) savedViews.delete(viewport);
      issue.value = error.code === "NOT_FOUND" ? "此 Project 下没有该 Room。" : "无权读取此 Room。";
      return true;
    }

    async function read(cursor?: string) {
      return decode(await host.request(TRANSCRIPT, "POST", {
        body: { project_id: scope.projectId, room_id: scope.roomId, ...(cursor ? { before: cursor } : {}) },
        signal: lifetime.signal,
      }), scope);
    }

    function merge(rows: readonly Turn[]) {
      const indexed = new Map(turns.value.map((turn) => [turn.delivery_id, turn]));
      for (const row of rows) {
        const known = indexed.get(row.delivery_id);
        if (known && (row.generation < known.generation || row.message_id !== known.message_id
            || row.agent_id !== known.agent_id || row.branch_id !== known.branch_id
            || row.sequence !== known.sequence || (known.turn_id && known.turn_id !== row.turn_id))) continue;
        if (row.detail_pending && known && !known.detail_pending && expandedDetails.has(row.delivery_id)
            && sameTurn(row, known) && row.state === known.state
            && row.reply?.message_id === known.reply?.message_id) continue;
        indexed.set(row.delivery_id, row);
      }
      turns.value = [...indexed.values()].sort((a, b) => BigInt(a.sequence) < BigInt(b.sequence) ? -1 : 1);
    }

    async function loadDetail(row: Turn) {
      if (loadingDetails.value.has(row.delivery_id)) return;
      const version = accessVersion;
      loadingDetails.value = new Set([...loadingDetails.value, row.delivery_id]);
      detailErrors.value = new Set([...detailErrors.value].filter((item) => item !== row.delivery_id));
      try {
        const detail = await readTurnDetail(host, address, row, lifetime.signal);
        const current = turns.value.find((item) => item.delivery_id === row.delivery_id);
        if (lifetime.signal.aborted || version !== accessVersion || !current || !sameTurn(current, detail)
            || current.reply?.message_id !== detail.reply?.message_id
            || current.state !== detail.state) return;
        const saved = position();
        expandedDetails.add(row.delivery_id);
        merge([{ ...detail, agent_name: row.agent_name }]);
        await nextTick();
        restore(saved);
      } catch (error) {
        if (lifetime.signal.aborted || version !== accessVersion) return;
        if (object(error) && error.code === "ACCESS_DENIED" && revoke(error)) return;
        detailErrors.value = new Set([...detailErrors.value, row.delivery_id]);
      } finally {
        loadingDetails.value = new Set([...loadingDetails.value].filter((item) => item !== row.delivery_id));
      }
    }

    async function refreshPage(resetHistory = false) {
      const version = accessVersion;
      try {
        const page = await read();
        if (lifetime.signal.aborted || version !== accessVersion) return;
        const saved = resetHistory ? { bottom: true, offset: 0, scrollTop: 0 }
          : !verified.value && !version && cached ? cached.position : position();
        if (resetHistory || (snapshot.value?.attachments_enabled && !page.attachments_enabled)
            || (snapshot.value?.human_input_enabled && !page.human_input_enabled)) {
          accessVersion++;
          expandedDetails.clear();
          turns.value = [];
          loadedEarlier = false;
        }
        if (!loadedEarlier) {
          before.value = page.next_before;
          const through = BigInt(page.archive_through);
          turns.value = turns.value.filter((turn) => BigInt(turn.sequence) > through);
        }
        snapshot.value = page;
        verified.value = true;
        merge(page.turns);
        issue.value = "";
        const currentIds = new Set(page.turns.map((turn) => turn.delivery_id));
        const older = turns.value.filter((turn) =>
          (active(turn) || turn.state === "paused") && !currentIds.has(turn.delivery_id),
        );
        if (older.length) {
          const targets = Array.from({ length: Math.min(2, older.length) }, () =>
            older[oldTurnCursor++ % older.length]!,
          );
          const rows = await Promise.allSettled(targets.map(async (turn) => {
            const page = await read(String(BigInt(turn.sequence) + 1n));
            return page.turns.filter((item) => item.delivery_id === turn.delivery_id);
          }));
          if (lifetime.signal.aborted || version !== accessVersion) return;
          if (rows.some((row) => row.status === "rejected" && revoke(row.reason))) return;
          merge(rows.flatMap((row) => row.status === "fulfilled" ? row.value : []));
        }
        await nextTick();
        restore(saved);
      } catch (error) {
        if (lifetime.signal.aborted || version !== accessVersion || revoke(error)) return;
        if (resetHistory) throw error;
        issue.value = "暂时无法读取轮次，正在重试。";
      }
    }

    function refresh(): Promise<void> {
      if (lifetime.signal.aborted || archivingHistory.value) return Promise.resolve();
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

    async function respond(row: Turn, request: HumanInput, answers: AskAnswer[] | ApprovalAnswer | null) {
      try {
        const current = turns.value.find((turn) => turn.delivery_id === row.delivery_id);
        if (!current || !sameTurn(current, row) || current.human_input?.request_id !== request.request_id
            || !snapshot.value?.human_input_enabled || snapshot.value.read_only) return;
        const receipt = await host.request("/api/project-room/respond", "POST", {
          body: {
            project_id: address.projectId, room_id: address.roomId, agent_id: row.agent_id,
            request_id: request.request_id, kind: request.kind ?? "ask", answers,
          },
          signal: lifetime.signal,
        });
        if (!object(receipt) || receipt.request_id !== request.request_id) throw new TypeError("答复回执与等待不符");
      } finally {
        await pending;
        await refresh();
      }
    }

    function inputCard(row: Turn, canRespond: boolean) {
      const request = row.human_input;
      if (!request || row.state !== "paused" || row.error !== "WAITING_HUMAN_INPUT") return null;
      const props = {
        key: JSON.stringify([request.request_id, row.generation, row.instance_id]),
        canRespond,
        respond: (answers: AskAnswer[] | ApprovalAnswer | null) => respond(row, request, answers),
      };
      return "questions" in request
        ? h(HumanInputForm, { ...props, request })
        : h(WorkspaceApproval, { ...props, request });
    }

    async function earlier() {
      if (loadingOlder.value || archivingHistory.value || !before.value) return;
      loadingOlder.value = true;
      olderIssue.value = "";
      const scroller = history.value;
      const version = accessVersion;
      try {
        const page = await read(before.value);
        if (lifetime.signal.aborted || version !== accessVersion) return;
        const height = scroller?.scrollHeight ?? 0;
        const top = scroller?.scrollTop ?? 0;
        loadedEarlier = true;
        before.value = page.next_before;
        merge(page.turns);
        await nextTick();
        if (scroller) scroller.scrollTop = top + scroller.scrollHeight - height;
      } catch (error) {
        if (lifetime.signal.aborted || version !== accessVersion || revoke(error)) return;
        olderIssue.value = "暂时无法读取更早的轮次。";
      } finally {
        loadingOlder.value = false;
      }
    }

    async function archiveHistory() {
      if (archivingHistory.value || loadingOlder.value || !verified.value || snapshot.value?.read_only)
        return;
      archivingHistory.value = true;
      archiveStatus.value = "";
      archiveFailed.value = false;
      clearTimeout(timer);
      try {
        const result = await host.request(`${TRANSCRIPT}/archive`, "POST", {
          body: { project_id: scope.projectId, room_id: scope.roomId },
          signal: lifetime.signal,
        });
        if (!object(result) || typeof result.changed !== "boolean")
          throw new TypeError("无法读取 Room 历史归档结果");
        await pending;
        if (lifetime.signal.aborted) return;
        await refreshPage(true);
        archiveStatus.value = result.changed ? "已归档较早的历史。" : "没有更多可归档的消息。";
      } catch {
        if (lifetime.signal.aborted) return;
        archiveFailed.value = true;
        archiveStatus.value = "无法更新历史归档。";
      } finally {
        archivingHistory.value = false;
        clearTimeout(timer);
        if (!lifetime.signal.aborted) timer = window.setTimeout(refresh, 1500);
      }
    }

    let unsubscribe: (() => void) | undefined;
    onMounted(() => {
      unsubscribe = host.connection.subscribe((state) => { if (state === "connected") void refresh(); });
      window.addEventListener("focus", refresh);
      void refresh();
    });
    onBeforeUnmount(() => {
      if (viewport && verified.value && snapshot.value) {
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
      const current = verified.value ? snapshot.value : null;
      const archivedNext = current && current.archive_through !== "0" && before.value
        && BigInt(before.value) <= BigInt(current.archive_through) + 1n;
      const canArchive = props.scope.historyArchiveEnabled && verified.value && current && !current.read_only
        && turns.value.length > 0;
      const composer: ProjectComposerScope = {
        ...address,
        memberRevision: props.scope.memberRevision,
        attachmentsEnabled: current?.attachments_enabled === true,
        readOnly: !verified.value || !current || current.read_only,
        seenRequestIds: new Set(turns.value.flatMap((turn) => turn.client_request_id ? [turn.client_request_id] : [])),
        refresh,
      };
      return h("section", {
        class: "project-room room-card-surface", "aria-label": "Project Room 聊天",
        style: { "--room-column-width": `${column.width()}rem` },
      }, [
        h("style", roomCardStyles + projectRoomStyles),
        h("header", { class: "project-room-header" }, [
          h("div", { class: "project-room-header-main" }, [
            h("h2", { title: current?.title }, current?.title ?? "Room 聊天"),
            props.scope.memberCount !== undefined && h("p", { class: "project-room-meta" }, `${props.scope.memberCount} 位成员`),
            current?.read_only && h("p", "此 Room 只读。"),
            issue.value && h("p", { role: "status" }, issue.value),
          ]),
          current && props.scope.openDetails && h("button", {
            type: "button", "aria-haspopup": "dialog", "aria-controls": props.scope.detailsId,
            "aria-expanded": props.scope.detailsOpen, onClick: props.scope.openDetails,
          }, "详情"),
        ]),
        props.historyArchiveTarget && (canArchive || archiveStatus.value)
          && h(Teleport, { to: props.historyArchiveTarget }, [
            h("div", { class: "room-history-actions" }, [
              canArchive && h("button", {
                type: "button", disabled: archivingHistory.value || loadingOlder.value,
                onClick: archiveHistory,
              }, "归档较早消息"),
              archiveStatus.value && h("p", { role: archiveFailed.value ? "alert" : "status" }, archiveStatus.value),
            ]),
          ]),
        h("div", { class: "project-room-flow", ref: flow }, [
          h("div", {
            id: historyId, class: "project-room-history", ref: history, "data-room-scroll": "",
            role: "region", "aria-label": "聊天记录", tabindex: 0, onScrollPassive: onScroll,
          }, [
            h("div", { class: "project-room-column" }, [
              current && before.value && h("div", { class: "project-room-pager" }, [
                h("button", {
                  type: "button", disabled: loadingOlder.value || archivingHistory.value, onClick: earlier,
                }, archivedNext ? "加载更多归档消息" : "读取更早的轮次"),
                olderIssue.value && h("p", { role: "alert" }, olderIssue.value),
              ]),
              current && !turns.value.length && h("p", { class: "project-room-empty" }, "暂无消息。"),
              h("ol", { class: "project-room-entries", role: "list" },
                (current ? turns.value : []).map((row) => turnRow(row, address, now.value, host,
                  current?.attachments_enabled === true,
                  props.scope.turnControlEnabled && verified.value && current && !current.read_only && isTurnControlTarget(row)
                    ? h(TurnControls, {
                        api, projectId: address.projectId, target: row, surface: "room",
                        refresh: async () => {
                          await pending;
                          await refresh();
                        },
                        receipt: (value: unknown) => {
                          if (!lifetime.signal.aborted && isTurnData(value) && sameTurn(value, row)) {
                            const currentTurn = turns.value.find((turn) => turn.delivery_id === row.delivery_id);
                            if (!currentTurn || !sameTurn(currentTurn, row) || currentTurn.state !== row.state) return;
                            merge([{ ...currentTurn, ...value, agent_name: row.agent_name }]);
                          }
                        },
                      })
                    : null,
                  current?.human_input_enabled ? inputCard(row, !current.read_only) : null,
                  row.detail_pending ? h("button", {
                    type: "button", disabled: loadingDetails.value.has(row.delivery_id), onClick: () => loadDetail(row),
                  }, detailErrors.value.has(row.delivery_id) ? "重试读取完整轮次"
                    : loadingDetails.value.has(row.delivery_id) ? "正在读取完整轮次…" : "读取完整轮次") : null))),
            ]),
          ]),
          column.handle("left", historyId),
          column.handle("right", historyId),
        ]),
        current && slots.composer && h("div", { class: "project-room-composer" }, slots.composer(composer)),
      ]);
    };
  },
});
