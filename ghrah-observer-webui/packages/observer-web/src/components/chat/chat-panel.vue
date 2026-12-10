<!--
SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>

SPDX-License-Identifier: Apache-2.0
-->

<script setup lang="ts">
import type { ChainTarget, ChatBlock, OptimisticChatEntry } from "@ghrah/observer-core";
import { generateRequestId, type RoomSendPayload } from "@ghrah/protocol";
import {
  roomKey,
  useAgentsStore,
  useChatStore,
  useConnectionStore,
  useRoomsStore,
  useTranscriptStore,
} from "@ghrah/observer-core";
import {
  computed,
  nextTick,
  onActivated,
  onDeactivated,
  onMounted,
  onScopeDispose,
  ref,
  watch,
} from "vue";
import { useI18n } from "vue-i18n";
import {
  CONVERSATION_WIDTH_DEFAULT_REM,
  CONVERSATION_WIDTH_MAX_REM,
  CONVERSATION_WIDTH_MIN_REM,
  CONVERSATION_WIDTH_STEP_REM,
  conversationWidthRem,
  previewConversationWidth,
  setConversationWidth,
} from "@/composables/useConversationWidth";
import { useObserver } from "@/composables/useObserver";
import { useRoomMemberLabel } from "@/composables/useRoomMemberLabel";
import { useWorkspaceColumns } from "@/composables/useWorkspaceColumns";
import RoomConversation from "@/components/room/room-conversation.vue";
import ConversationResizer from "./conversation-resizer.vue";
import MessageInput from "./message-input.vue";
import RoomDetailDrawer, { type DeliveryDiagnostic } from "./room-detail-drawer.vue";
import UiButton from "@/components/ui/button.vue";
import UiSelect from "@/components/ui/select.vue";

const props = defineProps<{
  projectId: string;
  roomId: string;
}>();

const emit = defineEmits<{
  roomInvalidated: [target: { projectId: string; roomId: string }];
  openAgent: [target: ChainTarget];
}>();

const chat = useChatStore();
const agents = useAgentsStore();
const rooms = useRoomsStore();
const transcript = useTranscriptStore();
const connection = useConnectionStore();
const {
  roomSend,
  refreshRoom,
  loadOlder,
  loadHistoryGap,
  rememberRoomHistory,
  archiveRoomHistory,
} = useObserver();
const refreshing = ref(false);
const deliveryError = ref("");
async function refreshDeliveries() {
  if (refreshing.value || connection.state !== "connected") return;
  const target = { projectId: props.projectId, roomId: props.roomId };
  refreshing.value = true;
  deliveryError.value = "";
  try {
    await refreshRoom(target);
  } catch (error) {
    if (props.projectId === target.projectId && props.roomId === target.roomId) {
      deliveryError.value = String(error);
    }
  } finally {
    refreshing.value = false;
  }
}
const { t } = useI18n();
const memberLabel = useRoomMemberLabel();

const messageContainer = ref<HTMLElement | null>(null);

// 会话区容器：只用于量出可用宽度，手柄也挂在它上面定位。
const conversationArea = ref<HTMLElement | null>(null);
const columnMode = useWorkspaceColumns();
/** 可用宽度（rem）；0 表示尚未测量。 */
const availableRem = ref(0);
/** 手柄要让出的总宽度：列两侧各留一格，手柄只占其中靠近列的一小段。 */
const RESIZER_GUTTER_REM = 3;

// 只在宽屏可调：窄屏下列宽本就该占满，给出抓手只会诱导用户把自己的
// 阅读区拖成一条缝。exclusive（<1024px）与 rail 两档都不放开。
const resizable = computed(
  () =>
    (columnMode.value === "mid" || columnMode.value === "wide") &&
    availableRem.value > CONVERSATION_WIDTH_MIN_REM + RESIZER_GUTTER_REM,
);

// 上限随可用宽度收缩，保证列永远不会吃掉手柄的位置：这样拖拽途中手柄
// 不会突然消失（那会打断指针捕获），也不会压住列的滚动条。
const maxWidthRem = computed(() =>
  Math.max(
    CONVERSATION_WIDTH_MIN_REM,
    Math.min(CONVERSATION_WIDTH_MAX_REM, availableRem.value - RESIZER_GUTTER_REM),
  ),
);

// 可用宽度随窗口与字号变化，交给容器自身的尺寸变化驱动。
let areaObserver: ResizeObserver | null = null;
watch(conversationArea, (area) => {
  areaObserver?.disconnect();
  areaObserver = null;
  if (!area) {
    availableRem.value = 0;
    return;
  }
  const measure = () => {
    const root = Number.parseFloat(getComputedStyle(document.documentElement).fontSize);
    availableRem.value = Number.isFinite(root) && root > 0 ? area.clientWidth / root : 0;
  };
  measure();
  if (typeof ResizeObserver === "function") {
    areaObserver = new ResizeObserver(measure);
    areaObserver.observe(area);
  }
});
onScopeDispose(() => {
  areaObserver?.disconnect();
  areaObserver = null;
});

/** 视口距底部在该阈值内视为"贴底"，新消息到达时才自动跟随滚底。 */
const NEAR_BOTTOM_PX = 40;
const HISTORY_TRIGGER_PX = 96;
const sticky = ref(true);
const viewActive = ref(true);

const room = computed(() => {
  const current = rooms.rooms.get(props.roomId);
  return current?.project_id === props.projectId ? current : null;
});

const roomEntries = computed(() => transcript.entriesOf(props));
const historyScope = computed(() => roomKey(props));
const historyCursor = computed(() => transcript.room(props)?.nextBeforeSeq ?? null);
const archiveThroughSeq = computed(() => transcript.room(props)?.archiveThroughSeq ?? 0);
const archivedHistoryNext = computed(
  () =>
    archiveThroughSeq.value > 0 &&
    historyCursor.value !== null &&
    historyCursor.value <= archiveThroughSeq.value + 1,
);
const historyGap = computed(() => transcript.room(props)?.historyGap ?? null);
const historyLoaded = computed(() => transcript.has(props) && roomEntries.value.length > 0);
type HistoryRead = "older" | "gap";
const historyRequest = ref<{ scope: string; kind: HistoryRead }>();
const historyError = ref<HistoryRead>();
const loadingHistory = computed(() =>
  historyRequest.value?.scope === historyScope.value ? historyRequest.value.kind : undefined,
);
const canLoadHistory = computed(
  () => viewActive.value && !!room.value && connection.state === "connected",
);
watch([historyScope, historyCursor, historyGap], () => {
  historyError.value = undefined;
});

async function loadEarlier(kind: HistoryRead, includeArchived = true) {
  const cursor = kind === "gap" ? historyGap.value : historyCursor.value;
  if (cursor === null || !canLoadHistory.value || loadingHistory.value) return;
  const scope = historyScope.value;
  historyRequest.value = { scope, kind };
  historyError.value = undefined;
  try {
    const target = { projectId: props.projectId, roomId: props.roomId };
    if (kind === "gap") await loadHistoryGap(target);
    else if (includeArchived) await loadOlder(target);
    else await loadOlder(target, false);
  } catch {
    if (historyScope.value === scope && connection.state === "connected") historyError.value = kind;
  } finally {
    if (historyRequest.value?.scope === scope) historyRequest.value = undefined;
  }
}

const outgoingCount = computed(
  () =>
    chat.entries.filter(
      (entry) => entry.projectId === props.projectId && entry.roomId === props.roomId,
    ).length,
);
const messageCount = computed(() => roomEntries.value.length + outgoingCount.value);
const turnCount = computed(() => transcript.room(props)?.turns.size ?? 0);

const canChat = computed(() => room.value !== null && connection.state === "connected");
const archivingHistory = ref(false);
const archiveStatus = ref<"archived" | "unchanged" | "failed">();

async function archiveHistory() {
  if (!canChat.value || archivingHistory.value) return;
  const scope = historyScope.value;
  archivingHistory.value = true;
  archiveStatus.value = undefined;
  try {
    const changed = await archiveRoomHistory({ projectId: props.projectId, roomId: props.roomId });
    if (historyScope.value === scope) archiveStatus.value = changed ? "archived" : "unchanged";
  } catch {
    if (historyScope.value === scope) archiveStatus.value = "failed";
  } finally {
    archivingHistory.value = false;
  }
}

watch(historyScope, () => {
  archiveStatus.value = undefined;
});

/** 详情抽屉：运维信息（投递状态、协议错误、Room 管理）按需展开。 */
const detailOpen = ref(false);
watch(
  () => props.roomId,
  () => {
    detailOpen.value = false;
  },
);

const deliveryDiagnostics = computed<DeliveryDiagnostic[]>(() =>
  roomEntries.value.flatMap((entry) =>
    (entry.deliveries ?? [])
      .filter((delivery) => delivery.state !== "completed")
      .map((delivery) => ({
        id: delivery.delivery_id,
        recipient: displayName(delivery.recipient_id),
        state: delivery.state,
        detail: delivery.blocked_reason || delivery.error || undefined,
      })),
  ),
);

/** 会话头一行元信息：成员数 · 消息数 · 连接状态。 */
const roomMeta = computed(() => {
  const current = room.value;
  if (!current) return "";
  return t("chat.meta", {
    members: current.members.length,
    messages: messageCount.value,
    state: t(`app.status.${connection.state}`),
  });
});

const deliveryPolicy = ref<RoomSendPayload["delivery_policy"]>("queue");
watch(
  () => [props.projectId, props.roomId],
  () => {
    deliveryPolicy.value = "queue";
  },
);

async function handleSend(targets: string[], content: string, blocks: ChatBlock[] = []) {
  const projectId = props.projectId;
  const roomId = props.roomId;
  const currentRoom = room.value;
  if (!roomId || !projectId || !currentRoom) return;
  if (!content && blocks.length === 0) return;
  const target = { projectId, roomId };
  chat.clearBlockLoss(roomId);
  const pending = chat.addPendingEntry({
    ...target,
    to: roomId,
    content,
    agentName: "",
    targets,
    blocks,
    roomSend: { requestId: generateRequestId(), deliveryPolicy: deliveryPolicy.value, blocks },
  });
  deliveryPolicy.value = "queue";
  void sendPending(pending);
  sticky.value = true;
  await nextTick(() => scrollToBottom());
}

async function sendPending(entry: OptimisticChatEntry) {
  const { projectId, roomId, clientSeq } = entry;
  if (!entry.roomSend) return;
  const { requestId, deliveryPolicy, blocks } = entry.roomSend;
  const target = { projectId, roomId };
  try {
    const result = await roomSend(target, clientSeq, entry.content, entry.targets ?? [], blocks, {
      requestId,
      deliveryPolicy,
    });
    if (result == null) {
      chat.markPendingErrorBySeq(target, clientSeq, t("chat.sendFailedDisconnected"), true);
    } else if (!result.success) {
      chat.markPendingErrorBySeq(target, clientSeq, result.error ?? t("agentEntity.failed"));
    }
  } catch (error) {
    chat.markPendingErrorBySeq(
      target,
      clientSeq,
      t("chat.sendFailed", { msg: String(error ?? "") }),
      true,
    );
  }
}

function retrySend(clientSeq: number) {
  if (!canChat.value) return;
  const pending = chat.retryRoomSend(props, clientSeq);
  if (pending) void sendPending(pending);
}

/** 旧核会静默忽略 content_blocks：服务端回读没带回媒体块时给出可见提示。 */
const blockLossNotice = computed(() => chat.blockLossRooms.has(props.roomId));

let previousScrollTop = 0;
let readingAnchor: HistoryAnchor | null = null;
const anchorFallback = ref(false);

function rememberAnchor(anchor: HistoryAnchor | null) {
  readingAnchor = anchor;
  rememberRoomHistory(
    props,
    anchor?.firstSeq !== undefined
      ? { firstSeq: anchor.firstSeq, lastSeq: anchor.lastSeq ?? anchor.firstSeq }
      : null,
  );
}

function scrollToBottom() {
  const el = messageContainer.value;
  if (!el) return;
  el.scrollTop = el.scrollHeight;
  previousScrollTop = el.scrollTop;
  rememberAnchor(null);
  anchorFallback.value = false;
}

function isNearBottom(): boolean {
  const el = messageContainer.value;
  if (!el) return true;
  return el.scrollHeight - el.scrollTop - el.clientHeight <= NEAR_BOTTOM_PX;
}

let applyingWidth = false;

function handleScroll(): void {
  const el = messageContainer.value;
  if (!el || !viewActive.value || el.scrollTop === previousScrollTop) return;
  const enteredHistory =
    previousScrollTop > HISTORY_TRIGGER_PX && el.scrollTop <= HISTORY_TRIGGER_PX;
  previousScrollTop = el.scrollTop;
  // 调宽引起的滚动是程序式位置校正，不代表用户改变贴底/上翻意图。
  if (applyingWidth) return;
  sticky.value = isNearBottom();
  rememberAnchor(sticky.value ? null : (firstVisibleEntry(el) ?? readingAnchor));
  anchorFallback.value = false;
  if (
    enteredHistory &&
    !sticky.value &&
    !archivedHistoryNext.value &&
    historyError.value !== "older"
  )
    void loadEarlier("older", false);
}

interface HistoryAnchor {
  scope: string;
  entryId?: string;
  turnId?: string;
  seq?: number;
  firstSeq?: number;
  lastSeq?: number;
  offset: number;
}

const rowsSelector = "[data-room-item][data-entry-id], [data-room-item][data-turn-id]";
const entriesById = computed(
  () => new Map(roomEntries.value.map((entry) => [entry.entry_id, entry])),
);
function sequenceOf(node: HTMLElement) {
  const { entryId, historySeq } = node.dataset;
  if (entryId) return entriesById.value.get(entryId)?.seq;
  if (historySeq !== undefined) return Number(historySeq);
}

function firstVisibleEntry(el: HTMLElement): HistoryAnchor | null {
  const container = el.getBoundingClientRect();
  let anchor: HistoryAnchor | null = null;
  for (const node of el.querySelectorAll<HTMLElement>(rowsSelector)) {
    const rect = node.getBoundingClientRect();
    if (rect.top >= container.bottom) break;
    if (rect.bottom <= container.top) continue;
    const { entryId, turnId } = node.dataset;
    const seq = sequenceOf(node);
    if (!anchor) {
      const replyTurn = entryId ? entriesById.value.get(entryId)?.turn_id : null;
      anchor = {
        scope: historyScope.value,
        entryId,
        turnId: turnId ?? replyTurn ?? undefined,
        seq,
        offset: rect.top - container.top,
      };
    }
    if (seq !== undefined) {
      anchor.firstSeq = Math.min(anchor.firstSeq ?? seq, seq);
      anchor.lastSeq = Math.max(anchor.lastSeq ?? seq, seq);
    }
  }
  return anchor;
}

function restoreEntryAnchor(el: HTMLElement, anchor: HistoryAnchor, allowFallback = false) {
  if (anchor.scope !== historyScope.value) return;
  const entry = anchor.entryId
    ? el.querySelector<HTMLElement>(
        `[data-room-item][data-entry-id="${CSS.escape(anchor.entryId)}"]`,
      )
    : null;
  let node =
    entry ??
    (anchor.turnId
      ? el.querySelector<HTMLElement>(
          `[data-room-item][data-turn-id="${CSS.escape(anchor.turnId)}"]`,
        )
      : null);
  const anchorSeq = anchor.seq ?? anchor.firstSeq;
  if (!node && allowFallback && transcript.has(props) && anchorSeq !== undefined) {
    let distance = Infinity;
    for (const candidate of el.querySelectorAll<HTMLElement>(rowsSelector)) {
      const seq = sequenceOf(candidate);
      if (seq === undefined || Math.abs(seq - anchorSeq) >= distance) continue;
      node = candidate;
      distance = Math.abs(seq - anchorSeq);
    }
    if (node) anchorFallback.value = true;
  }
  if (!node) return;
  const containerTop = el.getBoundingClientRect().top;
  const delta = node.getBoundingClientRect().top - containerTop - anchor.offset;
  if (Math.abs(delta) > 0.5) el.scrollTop += delta;
  previousScrollTop = el.scrollTop;
  if (!sticky.value) rememberAnchor(firstVisibleEntry(el) ?? anchor);
}

let roomLayout: {
  container: HTMLElement;
  anchor: ReturnType<typeof firstVisibleEntry>;
  atBottom: boolean;
} | null = null;

function captureRoomLayout() {
  const container = messageContainer.value;
  if (!container || !viewActive.value || applyingWidth) return;
  const anchor = sticky.value ? null : (readingAnchor ?? firstVisibleEntry(container));
  roomLayout = { container, atBottom: sticky.value, anchor };
}

function restoreRoomLayout() {
  const saved = roomLayout;
  roomLayout = null;
  if (!saved || saved.container !== messageContainer.value || !viewActive.value || applyingWidth)
    return;
  if (saved.atBottom) scrollToBottom();
  else if (saved.anchor) restoreEntryAnchor(saved.container, saved.anchor, true);
}

function activateViewport() {
  viewActive.value = true;
  void nextTick(() => {
    const el = messageContainer.value;
    if (!viewActive.value || !el) return;
    if (sticky.value) scrollToBottom();
    else if (readingAnchor) restoreEntryAnchor(el, readingAnchor, true);
  });
}
onMounted(activateViewport);
onActivated(activateViewport);
onDeactivated(() => {
  viewActive.value = false;
  roomLayout = null;
});
onScopeDispose(() => {
  rememberRoomHistory(props, null);
});

/**
 * 调宽期间锁定纵向阅读位置：贴底时保持贴底，否则锚定第一条可见消息，
 * 宽度变化引起回流后把它放回原视口偏移，避免内容随拖拽上下漂移。
 */
function applyConversationWidth(value: number, commit: boolean) {
  const el = messageContainer.value;
  const keepBottom = sticky.value;
  const anchor = el && !keepBottom ? firstVisibleEntry(el) : null;
  applyingWidth = true;
  try {
    if (commit) setConversationWidth(value);
    else previewConversationWidth(value);
    if (!el) return;
    // 读一次 scrollHeight 强制回流，再按锚点校正位置。
    void el.scrollHeight;
    if (keepBottom) {
      scrollToBottom();
      return;
    }
    if (anchor) restoreEntryAnchor(el, anchor);
  } finally {
    applyingWidth = false;
  }
}

function previewWidth(value: number): void {
  applyConversationWidth(value, false);
}

function commitWidth(value: number): void {
  applyConversationWidth(value, true);
}

function resetWidth(): void {
  applyConversationWidth(CONVERSATION_WIDTH_DEFAULT_REM, true);
}

// 贴底时新消息才自动跟随滚底；上翻浏览历史不被打断
watch([messageCount, turnCount], () => {
  if (viewActive.value && sticky.value) {
    void nextTick(() => {
      if (viewActive.value && sticky.value) scrollToBottom();
    });
  }
});

/** 成员 ID → 显示名（subject_name / agents store / room 成员表回退原始值）。 */
function displayName(id: string): string {
  const projectId = props.projectId;
  const room = rooms.rooms.get(props.roomId);
  const member = room?.members.find((m) => m.subject === id);
  if (member) return memberLabel(member, projectId);
  return (
    agents.agentsForProject(projectId).find((a) => a.agentId === id || a.agentName === id)
      ?.agentName ?? id
  );
}
</script>

<template>
  <div class="relative flex flex-col h-full">
    <header class="room-header">
      <div class="room-header-main">
        <h3 class="room-header-title">{{ room ? room.name : t("chat.name") }}</h3>
        <p v-if="room" class="room-header-meta">{{ roomMeta }}</p>
        <span v-if="archiveStatus" :role="archiveStatus === 'failed' ? 'alert' : 'status'">
          {{ t(`room.history.archiveStatus.${archiveStatus}`) }}
        </span>
      </div>
      <div v-if="room" class="flex gap-2">
        <UiButton
          v-if="canChat && historyLoaded"
          type="button"
          variant="ghost"
          :disabled="archivingHistory"
          @click="archiveHistory"
        >
          {{ t("room.history.archive") }}
        </UiButton>
        <UiButton
          type="button"
          variant="secondary"
          :aria-expanded="detailOpen"
          aria-controls="room-detail-drawer"
          @click="detailOpen = !detailOpen"
        >
          {{ t("chat.detail.open") }}
        </UiButton>
      </div>
    </header>

    <div
      v-if="!room"
      class="flex-1 flex items-center justify-center text-gray-400 dark:text-gray-600 text-sm"
    >
      {{ t("chat.selectRoom") }}
    </div>

    <div v-else ref="conversationArea" class="relative flex min-h-0 flex-1 flex-col">
      <div
        ref="messageContainer"
        data-room-scroll
        class="chat-conversation flex-1 overflow-y-auto px-3 py-4"
        @scroll.passive="handleScroll"
      >
        <RoomConversation
          :key="historyScope"
          :room-id="roomId"
          :project-id="projectId"
          :can-send="canChat"
          @retry-send="retrySend"
          @open-agent="emit('openAgent', $event)"
          @vue:before-update="captureRoomLayout"
          @vue:updated="restoreRoomLayout"
        >
          <template #history>
            <div v-if="historyLoaded" class="room-history-pager">
              <UiButton
                v-if="historyCursor !== null"
                type="button"
                variant="ghost"
                size="xs"
                :aria-busy="loadingHistory === 'older'"
                :aria-disabled="!!loadingHistory || !canLoadHistory"
                @click="loadEarlier('older')"
              >
                {{
                  loadingHistory === "older"
                    ? t("room.history.loading")
                    : historyError === "older"
                      ? t("room.history.retry")
                      : archivedHistoryNext
                        ? t("room.history.loadArchived")
                        : t("room.history.loadEarlier")
                }}
              </UiButton>
              <span v-else role="status">{{ t("room.history.start") }}</span>
              <span v-if="historyError === 'older'" role="alert">{{
                t("room.history.loadFailed")
              }}</span>
            </div>
          </template>
          <template #history-gap>
            <div class="room-history-pager">
              <UiButton
                type="button"
                variant="ghost"
                size="xs"
                :aria-busy="loadingHistory === 'gap'"
                :aria-disabled="!!loadingHistory || !canLoadHistory"
                @click="loadEarlier('gap')"
              >
                {{
                  loadingHistory === "gap"
                    ? t("room.history.loading")
                    : historyError === "gap"
                      ? t("room.history.retry")
                      : t("room.history.loadGap")
                }}
              </UiButton>
              <span v-if="historyError === 'gap'" role="alert">{{
                t("room.history.loadFailed")
              }}</span>
            </div>
          </template>
        </RoomConversation>
      </div>

      <!-- 左右各一只手柄；窄屏列宽本就该占满，不放手柄以免诱导用户把自己拖窄。 -->
      <template v-if="resizable">
        <ConversationResizer
          side="left"
          :width="conversationWidthRem"
          :min="CONVERSATION_WIDTH_MIN_REM"
          :max="maxWidthRem"
          :step="CONVERSATION_WIDTH_STEP_REM"
          @preview="previewWidth"
          @commit="commitWidth"
          @reset="resetWidth"
        />
        <ConversationResizer
          side="right"
          :width="conversationWidthRem"
          :min="CONVERSATION_WIDTH_MIN_REM"
          :max="maxWidthRem"
          :step="CONVERSATION_WIDTH_STEP_REM"
          @preview="previewWidth"
          @commit="commitWidth"
          @reset="resetWidth"
        />
      </template>
    </div>

    <p v-if="room && anchorFallback" class="room-history-pager" role="status">
      {{ t("room.history.positionChanged") }}
    </p>
    <p v-if="blockLossNotice" class="chat-block-loss" role="status">
      {{ t("chat.sendFailedNoBlocks") }}
    </p>

    <MessageInput
      v-if="room"
      :disabled="!canChat"
      :members="room.members"
      :project-id="projectId"
      @send="handleSend"
    >
      <template #before-send>
        <UiSelect
          class="chat-delivery-policy"
          :model-value="deliveryPolicy"
          :disabled="!canChat"
          :aria-label="t('chat.input.deliveryPolicy')"
          @update:model-value="deliveryPolicy = $event === 'inject' ? 'inject' : 'queue'"
        >
          <option value="queue">{{ t("chat.input.deliveryQueue") }}</option>
          <option value="inject">{{ t("chat.input.deliveryInject") }}</option>
        </UiSelect>
      </template>
    </MessageInput>

    <RoomDetailDrawer
      :open="detailOpen"
      :room-id="roomId"
      :diagnostics="deliveryDiagnostics"
      :refreshing="refreshing"
      :delivery-error="deliveryError"
      @close="detailOpen = false"
      @refresh="refreshDeliveries"
      @room-invalidated="emit('roomInvalidated', $event)"
    />
  </div>
</template>

<style scoped>
/*
 * 消息流滚动条：细、无轨道底色，滑块复用边框语义色，暗色模式自动跟随 token。
 *
 * max-width 用 min() 再收一道：窗口变窄时列宽自动退到「可用宽度 - 3rem」，
 * 既不会顶掉手柄的位置，也不会让手柄被挤出视野。3rem 与 chat-panel 里的
 * RESIZER_GUTTER_REM 对应（两侧各 1.5rem）。
 *
 * 消息和轮次卡更新时保留第一个可见条目的偏移，调宽时复用同一锚点算法。
 */
.chat-conversation {
  display: flex;
  flex-direction: column;
  inline-size: 100%;
  margin-inline: auto;
  max-width: min(var(--width-conversation), calc(100% - 3rem));
  overflow-anchor: none;
  scrollbar-width: thin;
  scrollbar-color: var(--color-border-strong) transparent;
}

.room-history-pager {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: center;
  gap: var(--spacing-2);
  color: var(--color-text-muted);
  font-size: var(--font-ui-note);
}

.room-history-pager [role="alert"] {
  color: var(--color-danger);
}

.room-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 0.75rem;
  padding: 0.375rem 0.75rem;
  border-bottom: 1px solid var(--ui-panel-border);
  min-height: 3rem;
}

.room-header-main {
  min-width: 0;
}

.chat-delivery-policy :deep(select) {
  color: var(--color-text);
}

.room-header-title {
  margin: 0;
  font-size: var(--font-ui-body);
  font-weight: 600;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.room-header-meta {
  margin: 0.0625rem 0 0;
  color: var(--ui-panel-muted);
  font-size: var(--font-ui-note);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.chat-block-loss {
  margin: 0 0.75rem;
  padding: 0.5rem 0.75rem;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  background: var(--color-surface-2);
  color: var(--color-danger);
  font-size: var(--font-ui-note);
}
</style>
