// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

import { ActionNodeSchema, RoomInfoPayloadSchema } from "@ghrah/protocol";
import { createPinia, setActivePinia } from "pinia";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { projectTurnActivity } from "./room-activity.js";
import { useRoomsStore } from "./stores/rooms.js";
import { useTranscriptStore } from "./stores/transcript.js";
import { page, target, turn } from "./test-fixtures/transcript.js";

const agent = { projectId: target.projectId, agentId: "agent" };
const first = turn();
const openedAt = Date.parse(first.opened_at);

function hydrate(room: typeof target, card: typeof first) {
  const store = useTranscriptStore();
  const state = store.enterRoom(room);
  store.applyPage(
    state,
    page([], { project_id: room.projectId, room_id: room.roomId, turns: [card] }),
    "initial",
  );
  return store;
}

describe("Room turn activity", () => {
  beforeEach(() => setActivePinia(createPinia()));
  afterEach(() => vi.useRealTimers());

  it("buffers scoped signals before the transcript and isolates Rooms and projects", () => {
    const another = { ...target, roomId: "another" };
    const anotherProject = { ...target, projectId: "another" };
    const second = turn("open", { turn_id: "t2" });
    const store = useTranscriptStore();
    store.noteActivity(agent, first.turn_id, undefined, { kind: "generating", at: openedAt + 1 });
    hydrate(target, first);
    hydrate(another, second);
    hydrate(anotherProject, first);
    store.noteActivity(agent, undefined, undefined, { kind: "response", at: openedAt + 2 });
    expect(store.activityOf(target, first)).toMatchObject({ phase: "generating" });
    expect(store.activityOf(target, first)?.responseAt).toBeUndefined();
    expect(store.activityOf(another, second)).toBeUndefined();
    expect(store.activityOf(anotherProject, first)).toBeUndefined();

    store.noteActivity(agent, second.turn_id, another.roomId, {
      kind: "model_returned",
      at: openedAt + 3,
    });
    expect(store.activityOf(another, second)).toMatchObject({ phase: "model_returned" });
    expect(store.activityOf(target, first)?.phase).toBe("generating");
  });

  it("requires unique Room ownership for legacy events and drops old signals on reconnect", () => {
    vi.useFakeTimers();
    vi.setSystemTime(openedAt + 100);
    const store = hydrate(target, first);
    store.noteActivity(agent, undefined, undefined, { kind: "generating", at: openedAt + 1 });
    expect(store.activityOf(target, first)?.phase).toBe("generating");
    useRoomsStore().onRoomCreated({
      room: RoomInfoPayloadSchema.parse({
        project_id: target.projectId,
        room_id: "another",
        name: "Another Room",
        members: [{ subject: agent.agentId, subject_type: "agent", joined_at: "" }],
      }),
    });
    useRoomsStore().onRoomCreated({
      room: RoomInfoPayloadSchema.parse({
        project_id: target.projectId,
        room_id: target.roomId,
        name: "Room",
        members: [{ subject: agent.agentId, subject_type: "agent", joined_at: "" }],
      }),
    });
    store.noteActivity(agent, undefined, undefined, { kind: "model_returned", at: openedAt + 2 });
    expect(store.activityOf(target, first)?.phase).toBe("generating");
    store.resetActivity();
    store.noteActivity(agent, first.turn_id, target.roomId, { kind: "response", at: openedAt + 3 });
    expect(store.activityOf(target, first)).toBeUndefined();
    store.noteActivity(agent, first.turn_id, target.roomId, {
      kind: "generating",
      at: openedAt + 101,
    });
    expect(store.activityOf(target, first)?.phase).toBe("generating");
  });

  it("counts unique steps, ages the latest evidence and resumes at the next model call", () => {
    const store = hydrate(target, first);
    const node = ActionNodeSchema.parse({
      id: "step-1",
      ability_names: ["read_file"],
    });
    const note = (signal: Parameters<typeof store.noteActivity>[3]) =>
      store.noteActivity(agent, first.turn_id, target.roomId, signal);
    const activity = (now: number) =>
      projectTurnActivity(first, store.activityOf(target, first), openedAt + now);
    note({ kind: "node", node, at: openedAt + 1000 });
    note({ kind: "node", node, at: openedAt + 7000 });
    expect(activity(9000)).toMatchObject({
      phase: "recent_step",
      steps: 1,
      ability: "read_file",
      startedAt: openedAt,
      lastSignalAt: openedAt + 1000,
    });
    expect(activity(9001).phase).toBe("stale");
    note({ kind: "generating", at: openedAt + 9002 });
    note({ kind: "model_returned", at: openedAt + 8500 });
    expect(activity(9003)).toMatchObject({ phase: "generating", steps: 1 });
    note({ kind: "model_returned", at: openedAt + 9004 });
    expect(activity(9005)).toMatchObject({ phase: "model_returned", steps: 1 });
  });

  it("shows intermediate text without presenting a final ability as another reply", () => {
    const store = hydrate(target, first);
    const messages = [{ role: "ai", content_blocks: [{ type: "text", text: "Intermediate" }] }];
    store.noteActivity(agent, first.turn_id, target.roomId, {
      kind: "node",
      node: ActionNodeSchema.parse({ id: "draft", messages_delta: messages }),
      at: openedAt + 1,
    });
    expect(store.activityOf(target, first)).toMatchObject({
      phase: "drafting",
      preview: "Intermediate",
    });
    store.noteActivity(agent, first.turn_id, target.roomId, {
      kind: "node",
      node: ActionNodeSchema.parse({
        id: "end",
        messages_delta: messages,
        ability_names: ["end_task"],
      }),
      at: openedAt + 2,
    });
    expect(store.activityOf(target, first)).toMatchObject({ phase: "recent_step" });
    expect(store.activityOf(target, first)?.preview).toBeUndefined();
  });
});
