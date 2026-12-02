import type { GenerationPreviewPayload, RoomLogEntryPayload } from "@ghrah/protocol";
import { defineStore } from "pinia";
import { computed, ref } from "vue";
import type { ChatEntry } from "../projection.js";
import type { AgentTarget, RoomTarget } from "../scope.js";

export const DEFAULT_HUMAN_AUTHOR = "user";

interface LivePreview {
  cursor: number;
  entry: ChatEntry;
}

export const useChatStore = defineStore("ghrah-chat", () => {
  const entries = ref<ChatEntry[]>([]);
  const previews = ref<LivePreview[]>([]);
  const retiredGenerationIds = ref<string[]>([]);
  const currentAuthor = ref<string>(DEFAULT_HUMAN_AUTHOR);
  let pendingSeq = 0;

  function retireGeneration(generationId: string) {
    if (!generationId || retiredGenerationIds.value.includes(generationId)) return;
    retiredGenerationIds.value = [...retiredGenerationIds.value, generationId].slice(-200);
  }

  function addPendingEntry(partial: {
    projectId: string;
    to: string;
    content: string;
    agentName: string;
    agentId?: string;
    roomId: string;
    targets?: string[];
  }): ChatEntry {
    const seq = ++pendingSeq;
    const entry: ChatEntry = {
      projectId: partial.projectId,
      agentId: partial.agentId,
      from: currentAuthor.value,
      to: partial.to,
      content: partial.content,
      kind: "human_input",
      timestamp: new Date().toISOString(),
      nodeId: "",
      agentName: partial.agentName,
      childSeq: -seq,
      roomId: partial.roomId,
      targets: partial.targets?.length ? partial.targets : undefined,
      pending: true,
    };
    entries.value = [...entries.value, entry];
    return entry;
  }

  function entryContent(entry: RoomLogEntryPayload): string {
    const message = entry.data?.message;
    return typeof message === "string" ? message : JSON.stringify(entry.data ?? {});
  }

  function dropPreview(generationId: string) {
    previews.value = previews.value.filter((preview) => preview.entry.nodeId !== generationId);
  }

  function applyGenerationPreview(payload: GenerationPreviewPayload) {
    if (retiredGenerationIds.value.includes(payload.generation_id)) return;
    if (payload.status === "cancelled" || payload.status === "failed") {
      retireGeneration(payload.generation_id);
      dropPreview(payload.generation_id);
      return;
    }
    const visible = payload.text.trim();
    if (payload.status === "completed" && visible.length === 0) {
      retireGeneration(payload.generation_id);
      dropPreview(payload.generation_id);
      return;
    }
    if (!payload.room_id || visible.length === 0) {
      dropPreview(payload.generation_id);
      return;
    }
    const existing = previews.value.find(
      (preview) => preview.entry.nodeId === payload.generation_id,
    );
    if (existing && payload.cursor < existing.cursor) return;
    const entry: ChatEntry = {
      projectId: payload.project_id,
      agentId: payload.agent_id,
      from: payload.agent_name,
      to: payload.room_id,
      content: payload.text,
      kind: "conversation",
      timestamp: existing?.entry.timestamp ?? new Date().toISOString(),
      nodeId: payload.generation_id,
      agentName: payload.agent_name,
      childSeq: 0,
      roomId: payload.room_id,
      streaming: true,
      generationId: payload.generation_id,
    };
    const next = previews.value.filter((preview) => preview.entry.nodeId !== payload.generation_id);
    previews.value = [...next, { cursor: payload.cursor, entry }];
  }

  function previewsForRoom(projectId: string, roomId: string): ChatEntry[] {
    return previews.value
      .filter((preview) => preview.entry.projectId === projectId && preview.entry.roomId === roomId)
      .map((preview) => preview.entry);
  }

  function onRoomLogAppended(entry: RoomLogEntryPayload, projectId: string) {
    if (entry.author_type === "agent") {
      const stale = previews.value.filter(
        (preview) =>
          preview.entry.projectId === projectId &&
          preview.entry.roomId === entry.room_id &&
          (preview.entry.agentName === entry.author || preview.entry.agentId === entry.author),
      );
      for (const preview of stale) retireGeneration(preview.entry.nodeId);
      if (stale.length > 0) {
        const staleIds = new Set(stale.map((preview) => preview.entry.nodeId));
        previews.value = previews.value.filter((preview) => !staleIds.has(preview.entry.nodeId));
      }
    }
    if (entry.author_type !== "human" || entry.author !== currentAuthor.value) return;
    const content = entryContent(entry);
    const index = entries.value.findIndex(
      (pending) =>
        pending.pending === true &&
        pending.projectId === projectId &&
        pending.roomId === entry.room_id &&
        pending.content === content,
    );
    if (index < 0) return;
    const next = [...entries.value];
    next.splice(index, 1);
    entries.value = next;
  }

  function markPendingError(target: RoomTarget, content: string, error: string) {
    const index = entries.value.findIndex(
      (pending) =>
        pending.pending === true &&
        pending.projectId === target.projectId &&
        pending.roomId === target.roomId &&
        pending.content === content,
    );
    if (index < 0) return;
    const next = [...entries.value];
    next[index] = { ...next[index], pending: false, error };
    entries.value = next;
  }

  const allEntries = computed<ChatEntry[]>(() => entries.value);

  function setCurrentAuthor(author: string) {
    currentAuthor.value = author;
  }

  function clearAgent(target: AgentTarget) {
    entries.value = entries.value.filter(
      (entry) => entry.projectId !== target.projectId || entry.agentId !== target.agentId,
    );
    previews.value = previews.value.filter(
      (preview) =>
        preview.entry.projectId !== target.projectId || preview.entry.agentId !== target.agentId,
    );
  }

  function clearRoom(target: RoomTarget) {
    entries.value = entries.value.filter(
      (entry) => entry.projectId !== target.projectId || entry.roomId !== target.roomId,
    );
    previews.value = previews.value.filter(
      (preview) =>
        preview.entry.projectId !== target.projectId || preview.entry.roomId !== target.roomId,
    );
  }

  function clearProject(projectId: string) {
    entries.value = entries.value.filter((entry) => entry.projectId !== projectId);
    previews.value = previews.value.filter((preview) => preview.entry.projectId !== projectId);
  }

  function clearAll() {
    entries.value = [];
    previews.value = [];
    retiredGenerationIds.value = [];
    pendingSeq = 0;
  }

  return {
    entries,
    allEntries,
    currentAuthor,
    setCurrentAuthor,
    addPendingEntry,
    applyGenerationPreview,
    previewsForRoom,
    onRoomLogAppended,
    markPendingError,
    clearAgent,
    clearRoom,
    clearProject,
    clearAll,
  };
});
