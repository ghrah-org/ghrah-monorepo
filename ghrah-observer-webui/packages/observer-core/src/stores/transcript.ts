// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

import type {
  ActionNode,
  RoomTranscriptView,
  TranscriptEntryView,
  TurnCardView,
  TurnDetailView,
  TurnNodesPage,
} from "@ghrah/protocol";
import { defineStore } from "pinia";
import { reactive, shallowRef } from "vue";
import {
  addRoomActivitySignal,
  type RoomActivityEvidence,
  type RoomActivitySignal,
} from "../room-activity.js";
import { type AgentKey, roomKey, type RoomTarget } from "../scope.js";
import { useRoomsStore } from "./rooms.js";

export const MAX_CACHED_TRANSCRIPTS = 10;
export const MAX_TURN_DETAILS = 10;

export interface TurnTarget extends AgentKey {
  turnId: string;
}

export interface TranscriptRoom extends RoomTarget {
  entries: TranscriptEntryView[];
  turns: Map<string, TurnCardView>;
  nextBeforeSeq: number | null;
  archiveThroughSeq: number;
  historyGap: number | null;
  nextSinceSeq: number | null;
  latestSeq: number;
  readAt: string | null;
}

export type TranscriptPageMode = "initial" | "older" | "gap" | "incremental";

interface TurnTimeline {
  target: TurnTarget;
  view: TurnNodesPage;
  nodesByIndex: Map<number, ActionNode>;
  stepsAtPageStart: Map<number, number>;
}

function turnKey({ projectId, agentId, turnId }: TurnTarget): string {
  return JSON.stringify([projectId, agentId, turnId]);
}

export function isActiveTurn(turn: TurnCardView): boolean {
  return turn.status === "open" || turn.status === "waiting_hitl";
}

export function hasActiveDelivery(entry: TranscriptEntryView): boolean {
  return entry.deliveries.some(({ state }) => state === "pending" || state === "processing");
}

function withKnownOpener(incoming: TurnCardView, current?: TurnCardView): TurnCardView {
  if (
    !incoming.opener_entry_id &&
    current?.opener_entry_id &&
    current.opener_message_id === incoming.opener_message_id
  ) {
    return { ...incoming, opener_entry_id: current.opener_entry_id };
  }
  return incoming;
}

export const useTranscriptStore = defineStore("ghrah-transcript", () => {
  const rooms = shallowRef(new Map<string, TranscriptRoom>());
  const details = shallowRef(new Map<string, TurnTimeline>());
  const activity = reactive(new Map<string, RoomActivityEvidence>());
  let ignoreBefore = 0;
  const detailRecency = new Set<string>();
  const roomDirectory = useRoomsStore();

  function room(target: RoomTarget): TranscriptRoom | undefined {
    return rooms.value.get(roomKey(target));
  }

  function enterRoom(target: RoomTarget): TranscriptRoom {
    const key = roomKey(target);
    const next = new Map(rooms.value);
    const existing = next.get(key);
    const state =
      existing ??
      reactive<TranscriptRoom>({
        ...target,
        entries: [],
        turns: new Map(),
        nextBeforeSeq: null,
        archiveThroughSeq: 0,
        historyGap: null,
        nextSinceSeq: null,
        latestSeq: 0,
        readAt: null,
      });
    next.delete(key);
    next.set(key, state);
    if (next.size > MAX_CACHED_TRANSCRIPTS) {
      const evicted = [...next.entries()].find(
        ([, cached]) => cached !== state && cached.roomId !== roomDirectory.activeRoomId,
      );
      if (evicted) {
        next.delete(evicted[0]);
        clearActivityRoom(evicted[1]);
      }
    }
    rooms.value = next;
    discardUnusedDetails();
    return state;
  }

  function has(target: RoomTarget): boolean {
    return room(target)?.nextSinceSeq != null;
  }

  function entriesOf(target: RoomTarget): readonly TranscriptEntryView[] {
    return room(target)?.entries ?? [];
  }

  function turnsOf(target: RoomTarget): TurnCardView[] {
    return [...(room(target)?.turns.values() ?? [])];
  }

  function noteActivity(
    agent: AgentKey,
    turnId: string | undefined,
    roomId: string | undefined,
    signal: RoomActivitySignal,
  ) {
    if (
      !agent.projectId ||
      !agent.agentId ||
      !Number.isFinite(signal.at) ||
      signal.at < ignoreBefore
    )
      return;
    const candidates = [...rooms.value.values()].filter(
      (state) => state.projectId === agent.projectId && (!roomId || state.roomId === roomId),
    );
    if (!turnId) {
      if (
        !roomId &&
        [...roomDirectory.activeRooms.values()].filter(
          (item) =>
            item.project_id === agent.projectId &&
            item.members.some(
              (member) => member.subject_type === "agent" && member.subject === agent.agentId,
            ),
        ).length > 1
      )
        return;
      const active = candidates.flatMap((state) =>
        [...state.turns.values()].filter(
          (turn) =>
            turn.agent_name === agent.agentId &&
            isActiveTurn(turn) &&
            signal.at >= Date.parse(turn.opened_at),
        ),
      );
      if (active.length !== 1) return;
      turnId = active[0].turn_id;
    }
    const known = candidates.flatMap((state) => {
      const turn = state.turns.get(turnId);
      return turn?.agent_name === agent.agentId ? [turn] : [];
    });
    if (
      known.length &&
      known.every((turn) => !isActiveTurn(turn) || signal.at < Date.parse(turn.opened_at))
    )
      return;
    const target = { ...agent, turnId };
    const key = turnKey(target);
    const previous = activity.get(key);
    const next = addRoomActivitySignal(previous, target, roomId, signal);
    if (!next || next === previous) return;
    activity.delete(key);
    activity.set(key, next);
    if (activity.size > 256) activity.delete(activity.keys().next().value!);
  }

  function activityOf(target: RoomTarget, turn: TurnCardView): RoomActivityEvidence | undefined {
    const evidence = activity.get(
      turnKey({ projectId: target.projectId, agentId: turn.agent_name, turnId: turn.turn_id }),
    );
    if (!evidence || (evidence.roomId && evidence.roomId !== target.roomId)) return;
    if (
      !evidence.roomId &&
      [...rooms.value.values()].filter(
        (state) =>
          state.projectId === target.projectId &&
          state.turns.get(turn.turn_id)?.agent_name === turn.agent_name,
      ).length > 1
    )
      return;
    return evidence;
  }

  function clearActivityRoom(target: RoomTarget, state = room(target)) {
    for (const [key, evidence] of activity) {
      if (
        evidence.target.projectId === target.projectId &&
        (evidence.roomId === target.roomId ||
          (!evidence.roomId && state?.turns.has(evidence.target.turnId)))
      )
        activity.delete(key);
    }
  }

  function resetActivity() {
    activity.clear();
    ignoreBefore = Date.now();
  }

  function applyPage(
    state: TranscriptRoom,
    page: RoomTranscriptView,
    mode: TranscriptPageMode,
    historyGap: number | null = null,
  ) {
    const advancingFrom = state.nextSinceSeq;
    const history = mode === "older" || mode === "gap";
    const entries =
      mode === "initial"
        ? new Map<string, TranscriptEntryView>()
        : new Map(state.entries.map((entry) => [entry.entry_id, entry]));
    for (const entry of page.entries) {
      if (mode === "incremental" && advancingFrom !== null && entry.seq <= advancingFrom) continue;
      if (history && entries.has(entry.entry_id)) continue;
      entries.set(entry.entry_id, entry);
    }
    state.entries = [...entries.values()].sort((left, right) => left.seq - right.seq);

    const turns = mode === "initial" ? new Map<string, TurnCardView>() : new Map(state.turns);
    for (const incoming of page.turns) {
      const current = turns.get(incoming.turn_id);
      if (history && current) {
        turns.set(incoming.turn_id, withKnownOpener(current, incoming));
      } else {
        turns.set(incoming.turn_id, withKnownOpener(incoming, current));
      }
    }
    state.turns = turns;
    if (mode === "initial" || mode === "older") state.nextBeforeSeq = page.next_before_seq;
    if (page.archive_through_seq !== undefined) state.archiveThroughSeq = page.archive_through_seq;
    if (mode === "initial" || mode === "gap") state.historyGap = historyGap;
    if (mode === "initial") {
      state.nextSinceSeq = page.latest_seq;
      state.latestSeq = page.latest_seq;
      discardUnusedDetails();
    } else {
      if (mode === "incremental" && page.next_since_seq !== null) {
        state.nextSinceSeq = Math.max(advancingFrom ?? 0, page.next_since_seq);
      }
      state.latestSeq = Math.max(state.latestSeq, page.latest_seq);
    }
    state.readAt = page.read_at;
  }

  function replaceEntry(state: TranscriptRoom, entry: TranscriptEntryView): boolean {
    const index = state.entries.findIndex(
      (current) => current.entry_id === entry.entry_id && current.seq === entry.seq,
    );
    if (index < 0) return false;
    state.entries[index] = entry;
    return true;
  }

  function touchDetail(key: string) {
    detailRecency.delete(key);
    detailRecency.add(key);
  }

  function turnDetail(target: TurnTarget): TurnNodesPage | undefined {
    const key = turnKey(target);
    const detail = details.value.get(key)?.view;
    if (detail) touchDetail(key);
    return detail;
  }

  function setTurnDetail(
    state: TranscriptRoom,
    target: TurnTarget,
    detail: TurnDetailView | TurnNodesPage,
    beforeNodeId?: string,
  ) {
    const page: TurnNodesPage =
      "first_node_index" in detail
        ? detail
        : {
            ...detail,
            first_node_index: 0,
            steps_before: 0,
            next_before_node_id: null,
          };
    const key = turnKey(target);
    const cached = details.value.get(key);
    if (beforeNodeId && (!cached || cached.view.next_before_node_id !== beforeNodeId)) return;
    const start = page.first_node_index;
    const end = start + page.nodes.length;
    if (beforeNodeId && cached && end !== cached.view.first_node_index) {
      throw new Error("轮次节点历史已变化");
    }
    const keepCached =
      cached &&
      (beforeNodeId ||
        (page.turn.stats.node_count >= cached.view.turn.stats.node_count &&
          page.nodes.every((node, i) => {
            const previous = cached.nodesByIndex.get(start + i);
            return !previous || previous.id === node.id;
          })));
    const nodesByIndex = new Map(keepCached ? cached.nodesByIndex : undefined);
    const stepsAtPageStart = new Map(keepCached ? cached.stepsAtPageStart : undefined);
    const indicesById = new Map([...nodesByIndex].map(([index, node]) => [node.id, index]));
    for (const node of page.nodes) {
      const previousIndex = indicesById.get(node.id);
      if (previousIndex !== undefined) nodesByIndex.delete(previousIndex);
    }
    page.nodes.forEach((node, i) => nodesByIndex.set(start + i, node));
    stepsAtPageStart.set(start, page.steps_before);
    const tail =
      beforeNodeId && cached ? cached.view.first_node_index + cached.view.nodes.length : end;
    // 活动轮一次增长超过一页时，保留较早缓存，补齐缺口后再把两段接上。
    let first = tail;
    while (nodesByIndex.has(first - 1)) first--;
    const nodes: ActionNode[] = [];
    for (let i = first; i < tail; i++) nodes.push(nodesByIndex.get(i)!);
    const turn =
      beforeNodeId && cached
        ? cached.view.turn
        : withKnownOpener(page.turn, state.turns.get(target.turnId));
    if (!beforeNodeId) state.turns.set(target.turnId, turn);
    const view: TurnNodesPage = {
      turn,
      nodes,
      first_node_index: first,
      steps_before:
        stepsAtPageStart.get(first) ??
        Math.max(
          0,
          turn.stats.steps -
            nodes.filter(
              ({ metadata }) =>
                metadata.node_kind !== "compact" && metadata.node_kind !== "incomplete",
            ).length,
        ),
      next_before_node_id: first > 0 ? (nodes[0]?.id ?? null) : null,
    };
    const next = new Map(details.value);
    next.set(key, { target, view, nodesByIndex, stepsAtPageStart });
    touchDetail(key);
    if (next.size > MAX_TURN_DETAILS) {
      const evicted = detailRecency.values().next().value;
      if (evicted !== undefined) {
        detailRecency.delete(evicted);
        next.delete(evicted);
      }
    }
    details.value = next;
  }

  function discardUnusedDetails() {
    const remaining = new Map(details.value);
    for (const [key, { target }] of remaining) {
      const inUse = [...rooms.value.values()].some(
        (state) =>
          state.projectId === target.projectId &&
          state.turns.get(target.turnId)?.agent_name === target.agentId,
      );
      if (!inUse) {
        remaining.delete(key);
        detailRecency.delete(key);
      }
    }
    if (remaining.size !== details.value.size) details.value = remaining;
  }

  function removeTurn(state: TranscriptRoom, turnId: string) {
    state.turns.delete(turnId);
    discardUnusedDetails();
  }

  function clearRoom(target: RoomTarget) {
    clearActivityRoom(target);
    const key = roomKey(target);
    if (!rooms.value.has(key)) return;
    const next = new Map(rooms.value);
    next.delete(key);
    rooms.value = next;
    discardUnusedDetails();
  }

  function clearAgent(target: AgentKey) {
    for (const [key, evidence] of activity) {
      if (
        evidence.target.projectId === target.projectId &&
        evidence.target.agentId === target.agentId
      )
        activity.delete(key);
    }
    for (const state of rooms.value.values()) {
      if (state.projectId !== target.projectId) continue;
      for (const [turnId, turn] of state.turns) {
        if (turn.agent_name === target.agentId) {
          state.turns.delete(turnId);
        }
      }
    }
    discardUnusedDetails();
  }

  function clearProject(projectId: string) {
    for (const [key, evidence] of activity) {
      if (evidence.target.projectId === projectId) activity.delete(key);
    }
    const next = new Map(rooms.value);
    for (const [key, state] of rooms.value) {
      if (state.projectId !== projectId) continue;
      next.delete(key);
    }
    rooms.value = next;
    discardUnusedDetails();
  }

  function clearAll() {
    activity.clear();
    ignoreBefore = 0;
    rooms.value = new Map();
    details.value = new Map();
    detailRecency.clear();
  }

  return {
    rooms,
    room,
    enterRoom,
    has,
    entriesOf,
    turnsOf,
    noteActivity,
    activityOf,
    resetActivity,
    applyPage,
    replaceEntry,
    turnDetail,
    setTurnDetail,
    removeTurn,
    clearRoom,
    clearAgent,
    clearProject,
    clearAll,
  };
});
