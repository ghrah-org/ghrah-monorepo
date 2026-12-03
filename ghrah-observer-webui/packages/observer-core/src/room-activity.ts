// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

import type { ActionNode, TranscriptDeliveryView, TurnCardView } from "@ghrah/protocol";
import type { AgentKey } from "./scope.js";

export type RoomActivitySignal =
  | { kind: "generating" | "model_returned" | "response"; at: number }
  | { kind: "node"; at: number; node: ActionNode };

export type RoomActivityPhase =
  "queued" | "preparing" | "generating" | "model_returned" | "recent_step" | "drafting" | "stale";

export interface RoomActivityEvidence {
  target: AgentKey & { turnId: string };
  roomId?: string;
  lastSignalAt: number;
  phase: RoomActivityPhase;
  nodes: ReadonlySet<string>;
  responseAt?: number;
  ability?: string;
  preview?: string;
}

export interface RoomActivity {
  phase: RoomActivityPhase;
  startedAt: number;
  lastSignalAt?: number;
  steps: number;
  responseAt?: number;
  ability?: string;
  preview?: string;
}

export function pendingDeliveryActivity(delivery: TranscriptDeliveryView): boolean {
  return (
    delivery.display_state === "queued" ||
    delivery.display_state === "processing" ||
    delivery.display_state === "finalizing" ||
    (!delivery.display_state &&
      delivery.state === "pending" &&
      !delivery.turn_id &&
      !delivery.blocked_reason)
  );
}

function previewOf(node: ActionNode): string | undefined {
  if (node.ability_names?.some((name) => name === "conversation" || name === "end_task")) return;
  for (const message of [...(node.messages_delta ?? [])].reverse()) {
    if (message.role !== "ai") continue;
    for (const block of [...(message.content_blocks ?? [])].reverse()) {
      if (block.type === "text" && block.text.trim()) return block.text.trim().slice(0, 500);
    }
  }
}

export function addRoomActivitySignal(
  previous: RoomActivityEvidence | undefined,
  target: RoomActivityEvidence["target"],
  roomId: string | undefined,
  signal: RoomActivitySignal,
): RoomActivityEvidence | undefined {
  if (previous?.roomId && roomId && previous.roomId !== roomId) return previous;
  const scopedRoom = roomId ?? previous?.roomId;
  if (signal.kind === "response") {
    return {
      target,
      roomId: scopedRoom,
      lastSignalAt: previous?.lastSignalAt ?? signal.at,
      phase: previous?.phase ?? "preparing",
      nodes: previous?.nodes ?? new Set(),
      ability: previous?.ability,
      preview: previous?.preview,
      responseAt: Math.max(previous?.responseAt ?? 0, signal.at),
    };
  }
  const nodes = new Set(previous?.nodes);
  if (signal.kind === "node") {
    if (!signal.node.id || nodes.has(signal.node.id)) return previous;
    nodes.add(signal.node.id);
  }
  if (previous && signal.at < previous.lastSignalAt)
    return { ...previous, nodes, roomId: scopedRoom };
  if (signal.kind !== "node") {
    return {
      ...previous,
      target,
      roomId: scopedRoom,
      nodes,
      phase: signal.kind,
      lastSignalAt: signal.at,
    };
  }
  const preview = previewOf(signal.node);
  return {
    ...previous,
    target,
    roomId: scopedRoom,
    nodes,
    phase: preview ? "drafting" : "recent_step",
    lastSignalAt: signal.at,
    ability: signal.node.ability_names?.at(-1),
    preview,
  };
}

export function projectTurnActivity(
  turn: TurnCardView,
  evidence: RoomActivityEvidence | undefined,
  now: number,
): RoomActivity {
  const startedAt = Date.parse(turn.opened_at);
  const current = evidence && evidence.lastSignalAt >= startedAt ? evidence : undefined;
  return {
    phase: current && now - current.lastSignalAt > 8000 ? "stale" : (current?.phase ?? "preparing"),
    startedAt,
    lastSignalAt: current?.lastSignalAt,
    steps: Math.max(turn.stats.steps, current?.nodes.size ?? 0),
    responseAt: current?.responseAt,
    ability: current?.ability,
    preview: current?.preview,
  };
}
