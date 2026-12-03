// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

import { ActionNodeSchema } from "@ghrah/protocol";
import type {
  RoomTranscriptView,
  TranscriptEntryView,
  TurnDetailView,
  TurnNodesPage,
} from "@ghrah/protocol";
import { createPinia, setActivePinia } from "pinia";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { HttpError } from "./http.js";
import { useChatStore } from "./stores/chat.js";
import { MAX_CACHED_TRANSCRIPTS, useTranscriptStore } from "./stores/transcript.js";
import { deferred, entry, page, target, turn } from "./test-fixtures/transcript.js";
import { createTranscriptReader, type TranscriptReader } from "./transcript-reader.js";
import type { TurnApiClient } from "./turn-api.js";

function processingEntry(seq = 1): TranscriptEntryView {
  return entry(seq, {
    deliveries: [
      {
        delivery_id: "d",
        message_id: `message-${seq}`,
        recipient_id: "agent",
        state: "processing",
        error: null,
        blocked_reason: null,
        turn_id: "t",
        delivery_policy: "queue",
        display_state: "processing",
        queue_position: 0,
        queue_reason: null,
        cancelable: false,
        injection_step: null,
      },
    ],
  });
}

function nodePage(detail: TurnDetailView, extra: Partial<TurnNodesPage> = {}): TurnNodesPage {
  return {
    ...detail,
    first_node_index: 0,
    steps_before: 0,
    next_before_node_id: null,
    ...extra,
  };
}

function setup() {
  const roomTranscript = vi.fn<TurnApiClient["roomTranscript"]>();
  const turnNodes = vi.fn<TurnApiClient["turnNodes"]>();
  reader = createTranscriptReader({ roomTranscript, turnNodes });
  return { roomTranscript, turnNodes, reader };
}

let reader: TranscriptReader | undefined;
beforeEach(() => {
  setActivePinia(createPinia());
  vi.useFakeTimers();
});
afterEach(() => {
  reader?.dispose();
  reader = undefined;
  vi.useRealTimers();
});

it("starts incremental reads at zero in an empty Room and merges a burst of events", async () => {
  const { reader, roomTranscript } = setup();
  roomTranscript
    .mockResolvedValueOnce(page([]))
    .mockResolvedValueOnce(page([entry(1)], { next_since_seq: 1 }));
  await reader.loadInitial(target);
  for (let index = 0; index < 3; index += 1) reader.invalidate(target);
  await vi.advanceTimersByTimeAsync(149);
  expect(roomTranscript).toHaveBeenCalledTimes(1);
  await vi.advanceTimersByTimeAsync(1);
  expect(roomTranscript).toHaveBeenCalledTimes(2);
  expect(roomTranscript).toHaveBeenLastCalledWith(
    "p",
    "r",
    expect.objectContaining({ sinceSeq: 0 }),
  );
  expect(
    useTranscriptStore()
      .entriesOf(target)
      .map((item) => item.entry_id),
  ).toEqual(["entry-1"]);
});

it("refreshes a single terminal entry after a delivery operation with no new sequence", async () => {
  const { reader, roomTranscript } = setup();
  const failed = processingEntry(1);
  const [delivery] = failed.deliveries;
  delivery.state = "failed";
  delivery.display_state = "failed";
  const queued = {
    ...failed,
    deliveries: [{ ...delivery, state: "pending", display_state: "queued" }],
  };
  roomTranscript
    .mockResolvedValueOnce(page([failed, entry(2)]))
    .mockResolvedValueOnce(page([queued], { latest_seq: 2 }));
  await reader.loadInitial(target);
  await reader.refreshEntry(target, "entry-1");
  expect(roomTranscript).toHaveBeenLastCalledWith(
    "p",
    "r",
    expect.objectContaining({ beforeSeq: 2, limit: 1 }),
  );
  const store = useTranscriptStore();
  expect(store.entriesOf(target)).toEqual([queued, entry(2)]);
  expect(store.room(target)?.nextSinceSeq).toBe(2);
});

it("makes the initial history available before active turn details arrive", async () => {
  const { reader, roomTranscript, turnNodes } = setup();
  const detail = deferred<TurnNodesPage>();
  const turnTarget = { projectId: "p", agentId: "agent", turnId: "t" };
  roomTranscript.mockResolvedValueOnce(page([entry(1)], { turns: [turn()] }));
  turnNodes.mockReturnValueOnce(detail.promise);
  const ready = vi.fn();
  const entering = reader.loadInitial(target).then(ready);
  await vi.advanceTimersByTimeAsync(0);
  expect(ready).toHaveBeenCalledOnce();
  expect(useTranscriptStore().entriesOf(target)[0]?.entry_id).toBe("entry-1");
  expect(useTranscriptStore().turnDetail(turnTarget)).toBeUndefined();
  detail.resolve(nodePage({ turn: turn(), nodes: [] }));
  await entering;
  await vi.advanceTimersByTimeAsync(0);
  expect(useTranscriptStore().turnDetail(turnTarget)?.turn.turn_id).toBe("t");
});

it("drains incremental pages without replacing the earlier cursor and loads more history", async () => {
  const { reader, roomTranscript } = setup();
  roomTranscript
    .mockResolvedValueOnce(page([entry(3)], { next_before_seq: 3, has_more: true }))
    .mockResolvedValueOnce(page([entry(4)], { next_since_seq: 4, latest_seq: 5, has_more: true }))
    .mockResolvedValueOnce(page([entry(5)], { next_since_seq: 5 }))
    .mockResolvedValueOnce(page([entry(1), entry(2)], { latest_seq: 5 }));
  await reader.loadInitial(target);
  await reader.refreshRoom(target);
  await reader.loadOlder(target);
  expect(
    roomTranscript.mock.calls.map(([, , options]) => [options?.beforeSeq, options?.sinceSeq]),
  ).toEqual([
    [undefined, undefined],
    [undefined, 3],
    [undefined, 4],
    [3, undefined],
  ]);
  expect(useTranscriptStore().room(target)).toMatchObject({ nextSinceSeq: 5, nextBeforeSeq: null });
  expect(
    useTranscriptStore()
      .entriesOf(target)
      .map((item) => item.seq),
  ).toEqual([1, 2, 3, 4, 5]);
});

it("shares concurrent older reads and preserves newer facts when an older page overlaps", async () => {
  const { reader, roomTranscript } = setup();
  const older = deferred<RoomTranscriptView>();
  const boundary = entry(4, { content: "Current history entry" });
  roomTranscript
    .mockResolvedValueOnce(page([boundary], { next_before_seq: 4, has_more: true }))
    .mockReturnValueOnce(older.promise)
    .mockResolvedValueOnce(page([entry(5)], { next_since_seq: 5 }));
  await reader.loadInitial(target);
  const before = reader.loadOlder(target);
  expect(reader.loadOlder(target)).toBe(before);
  await vi.advanceTimersByTimeAsync(0);
  const after = reader.refreshRoom(target);
  expect(roomTranscript).toHaveBeenCalledTimes(2);
  older.resolve(
    page([entry(2), entry(3), { ...boundary, content: "Older snapshot" }], {
      next_before_seq: null,
    }),
  );
  await Promise.all([before, after]);
  const store = useTranscriptStore();
  expect(store.entriesOf(target)).toEqual([entry(2), entry(3), boundary, entry(5)]);
  expect(store.room(target)).toMatchObject({ nextBeforeSeq: null, nextSinceSeq: 5 });
  await reader.loadOlder(target);
  expect(roomTranscript).toHaveBeenCalledTimes(3);
});

it("retains the previous cursor and page when an older page cannot advance", async () => {
  const { reader, roomTranscript } = setup();
  roomTranscript
    .mockResolvedValueOnce(page([entry(3)], { next_before_seq: 3, has_more: true }))
    .mockResolvedValueOnce(page([entry(3)], { next_before_seq: 3, has_more: true }))
    .mockResolvedValueOnce(page([], { next_before_seq: null, has_more: false }));
  await reader.loadInitial(target);
  await expect(reader.loadOlder(target)).rejects.toMatchObject({ code: "cursor_stalled" });
  const store = useTranscriptStore();
  expect(store.entriesOf(target)).toEqual([entry(3)]);
  expect(store.room(target)?.nextBeforeSeq).toBe(3);
  await reader.loadOlder(target);
  expect(roomTranscript).toHaveBeenLastCalledWith(
    "p",
    "r",
    expect.objectContaining({ beforeSeq: 3 }),
  );
  expect(store.room(target)?.nextBeforeSeq).toBeNull();
});

it("continues from the committed cursor after reaching the catch-up batch limit", async () => {
  const { reader, roomTranscript } = setup();
  roomTranscript
    .mockResolvedValueOnce(page([]))
    .mockImplementation(async (_projectId, _roomId, options) => {
      const seq = (options?.sinceSeq ?? 0) + 1;
      return page([entry(seq)], { next_since_seq: seq, latest_seq: 6, has_more: seq < 6 });
    });
  await reader.loadInitial(target);
  reader.invalidate(target);
  await vi.advanceTimersByTimeAsync(150);
  expect(roomTranscript).toHaveBeenCalledTimes(6);
  expect(useTranscriptStore().room(target)?.nextSinceSeq).toBe(5);
  await vi.advanceTimersByTimeAsync(150);
  expect(roomTranscript).toHaveBeenLastCalledWith(
    "p",
    "r",
    expect.objectContaining({ sinceSeq: 5 }),
  );
  expect(useTranscriptStore().entriesOf(target)).toHaveLength(6);
});

it("stops a stalled incremental cycle and retries from the committed cursor", async () => {
  const { reader, roomTranscript } = setup();
  roomTranscript
    .mockResolvedValueOnce(page([entry(1)]))
    .mockResolvedValueOnce(page([], { next_since_seq: 1, latest_seq: 2, has_more: true }))
    .mockResolvedValueOnce(page([entry(2)], { next_since_seq: 2 }));
  await reader.loadInitial(target);

  await expect(reader.refreshRoom(target)).rejects.toMatchObject({ code: "cursor_stalled" });
  expect(roomTranscript).toHaveBeenCalledTimes(2);
  expect(useTranscriptStore().room(target)?.nextSinceSeq).toBe(1);
  expect(
    useTranscriptStore()
      .entriesOf(target)
      .map(({ entry_id }) => entry_id),
  ).toEqual(["entry-1"]);

  await vi.advanceTimersByTimeAsync(999);
  expect(roomTranscript).toHaveBeenCalledTimes(2);
  await vi.advanceTimersByTimeAsync(1);
  expect(roomTranscript.mock.calls.map(([, , options]) => options?.sinceSeq)).toEqual([
    undefined,
    1,
    1,
  ]);
  expect(useTranscriptStore().room(target)?.nextSinceSeq).toBe(2);
  expect(
    useTranscriptStore()
      .entriesOf(target)
      .map(({ entry_id }) => entry_id),
  ).toEqual(["entry-1", "entry-2"]);
});

it.each([
  ["completed", "closed"],
  ["failed", "failed"],
])(
  "reads %s delivery and %s turn when the incremental page is empty",
  async (deliveryState, turnStatus) => {
    const { reader, roomTranscript, turnNodes } = setup();
    const live = processingEntry();
    const done = entry(1, {
      deliveries: [{ ...live.deliveries[0], state: deliveryState, display_state: deliveryState }],
    });
    roomTranscript
      .mockResolvedValueOnce(page([live], { turns: [turn()] }))
      .mockResolvedValueOnce(page([], { latest_seq: 1, next_since_seq: 1 }))
      .mockResolvedValueOnce(page([done], { turns: [turn(turnStatus)] }));
    turnNodes
      .mockResolvedValueOnce(nodePage({ turn: turn(), nodes: [] }))
      .mockResolvedValueOnce(
        nodePage({ turn: turn(turnStatus, { opener_entry_id: null }), nodes: [] }),
      );
    await reader.loadInitial(target);
    await vi.advanceTimersByTimeAsync(1000);
    expect(roomTranscript).toHaveBeenLastCalledWith(
      "p",
      "r",
      expect.objectContaining({ beforeSeq: 2, limit: 1 }),
    );
    expect(useTranscriptStore().entriesOf(target)[0].deliveries[0].state).toBe(deliveryState);
    expect(useTranscriptStore().turnsOf(target)).toMatchObject([
      { status: turnStatus, opener_entry_id: "entry-1" },
    ]);
    expect(vi.getTimerCount()).toBe(0);
  },
);

it.each(["manual", "timer"])(
  "keeps the transcript and mirror on a %s delivery reread 404",
  async (source) => {
    const { reader, roomTranscript } = setup();
    const unavailable = vi.fn();
    reader.onRoomUnavailable(unavailable);
    roomTranscript
      .mockResolvedValueOnce(page([entry(1), processingEntry(2)]))
      .mockResolvedValueOnce(page([], { latest_seq: 2, next_since_seq: 2 }))
      .mockRejectedValueOnce(
        new HttpError({ status: 404, code: "not_found", message: "entry not found" }),
      );

    await reader.loadInitial(target);
    if (source === "manual") await expect(reader.refreshRoom(target)).resolves.toBeUndefined();
    else await vi.advanceTimersByTimeAsync(1000);

    expect(roomTranscript).toHaveBeenLastCalledWith(
      "p",
      "r",
      expect.objectContaining({ beforeSeq: 3, limit: 1 }),
    );
    expect(unavailable).not.toHaveBeenCalled();
    expect(useTranscriptStore().entriesOf(target)).toMatchObject([
      { entry_id: "entry-1" },
      { entry_id: "entry-2" },
    ]);
  },
);

it("refetches a cached empty detail once the turn reports recorded nodes", async () => {
  const { reader, roomTranscript, turnNodes } = setup();
  const active = turn("open", {
    stats: { ...turn().stats, steps: 2, node_count: 2 },
  });
  const nodes = [ActionNodeSchema.parse({ id: "n1", ability_names: ["read_file"] })];
  const scope = {
    projectId: target.projectId,
    agentId: active.agent_name,
    turnId: active.turn_id,
  };
  roomTranscript.mockResolvedValueOnce(page([entry(1)], { turns: [active] }));
  turnNodes
    .mockResolvedValueOnce(nodePage({ turn: active, nodes: [] }))
    .mockResolvedValueOnce(nodePage({ turn: active, nodes }));

  await reader.loadInitial(target);
  await vi.advanceTimersByTimeAsync(0);
  expect(useTranscriptStore().turnDetail(scope)?.nodes).toEqual([]);

  await reader.loadTurnDetail(target, active.turn_id);
  expect(turnNodes).toHaveBeenCalledTimes(2);
  expect(useTranscriptStore().turnDetail(scope)?.nodes).toHaveLength(1);
});

it("drops only the missing turn when its detail returns 404", async () => {
  const { reader, roomTranscript, turnNodes } = setup();
  const active = turn();
  const closed = turn("closed", { turn_id: "keep" });
  const scope = { projectId: target.projectId, agentId: "agent", turnId: active.turn_id };
  const keepScope = { ...scope, turnId: closed.turn_id };
  roomTranscript
    .mockResolvedValueOnce(page([entry(1)], { turns: [active, closed] }))
    .mockResolvedValueOnce(page([], { latest_seq: 1, next_since_seq: 1 }));
  turnNodes
    .mockResolvedValueOnce(nodePage({ turn: active, nodes: [] }))
    .mockResolvedValueOnce(nodePage({ turn: closed, nodes: [] }))
    .mockRejectedValueOnce(
      new HttpError({ status: 404, code: "not_found", message: "turn missing" }),
    );

  await reader.loadInitial(target);
  await reader.loadTurnDetail(target, closed.turn_id);
  expect(useTranscriptStore().turnDetail(scope)).toBeDefined();
  expect(useTranscriptStore().turnDetail(keepScope)).toBeDefined();
  const unavailable = vi.fn();
  reader.onRoomUnavailable(unavailable);

  await reader.refreshRoom(target);
  expect(
    useTranscriptStore()
      .turnsOf(target)
      .map(({ turn_id }) => turn_id),
  ).toEqual(["keep"]);
  expect(useTranscriptStore().turnDetail(scope)).toBeUndefined();
  expect(useTranscriptStore().turnDetail(keepScope)).toBeDefined();
  expect(
    useTranscriptStore()
      .entriesOf(target)
      .map(({ entry_id }) => entry_id),
  ).toEqual(["entry-1"]);
  expect(unavailable).not.toHaveBeenCalled();
});

it("retains a dirty event during an in-flight read and ignores a late result after clear", async () => {
  const { reader, roomTranscript } = setup();
  const first = deferred<RoomTranscriptView>();
  const second = deferred<RoomTranscriptView>();
  roomTranscript.mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise);
  const loading = reader.loadInitial(target);
  await vi.advanceTimersByTimeAsync(0);
  reader.invalidate(target);
  await vi.advanceTimersByTimeAsync(150);
  expect(roomTranscript).toHaveBeenCalledTimes(1);
  first.resolve(page([]));
  await loading;
  await vi.advanceTimersByTimeAsync(0);
  expect(roomTranscript).toHaveBeenCalledTimes(2);
  useTranscriptStore().clearRoom(target);
  second.resolve(page([entry(1)], { next_since_seq: 1 }));
  await vi.advanceTimersByTimeAsync(0);
  expect(useTranscriptStore().room(target)).toBeUndefined();
  expect(vi.getTimerCount()).toBe(0);
});

it("ignores the late page of an evicted Room", async () => {
  const { reader, roomTranscript } = setup();
  const pending = deferred<RoomTranscriptView>();
  roomTranscript.mockResolvedValueOnce(page([entry(1)])).mockReturnValueOnce(pending.promise);
  await reader.loadInitial(target);
  const refreshing = reader.refreshRoom(target);
  await vi.advanceTimersByTimeAsync(0);
  const signal = roomTranscript.mock.calls[1][2]?.signal;
  expect(signal?.aborted).toBe(false);

  const store = useTranscriptStore();
  for (let index = 0; index < MAX_CACHED_TRANSCRIPTS; index += 1) {
    store.enterRoom({ ...target, roomId: `other-${index}` });
  }
  expect(signal?.aborted).toBe(true);
  pending.resolve(page([entry(2)], { next_since_seq: 2 }));
  await refreshing;
  expect(store.room(target)).toBeUndefined();
  expect(roomTranscript).toHaveBeenCalledTimes(2);
});

it("routes the first Agent turn to loaded member Rooms and rejects responses from a cleared Agent read", async () => {
  const { reader, roomTranscript } = setup();
  const pending = deferred<RoomTranscriptView>();
  const directory = new Map([
    [
      target.roomId,
      {
        project_id: target.projectId,
        members: [{ subject: "agent", subject_type: "agent" }],
      },
    ],
  ]);
  roomTranscript
    .mockResolvedValueOnce(page([]))
    .mockReturnValueOnce(pending.promise)
    .mockResolvedValueOnce(page([], { next_since_seq: 0 }));
  await reader.loadInitial(target);
  reader.invalidateAgent("foreign", "agent", directory, { turnId: "t" });
  await vi.advanceTimersByTimeAsync(150);
  expect(roomTranscript).toHaveBeenCalledTimes(1);

  reader.invalidateAgent(target.projectId, "agent", directory, { turnId: "t" });
  await vi.advanceTimersByTimeAsync(150);
  expect(roomTranscript).toHaveBeenCalledTimes(2);
  reader.invalidateAgent(target.projectId, "agent", directory, { restart: true });
  useTranscriptStore().clearAgent({ projectId: target.projectId, agentId: "agent" });
  expect(roomTranscript.mock.calls[1][2]?.signal?.aborted).toBe(true);
  pending.resolve(page([entry(1)], { next_since_seq: 1, turns: [turn()] }));
  await vi.advanceTimersByTimeAsync(150);
  expect(roomTranscript).toHaveBeenCalledTimes(3);
  expect(useTranscriptStore().turnsOf(target)).toEqual([]);
  expect(useTranscriptStore().entriesOf(target)).toEqual([]);
});

it("matches identical optimistic sends in either arrival order using the log IDs", async () => {
  const { reader, roomTranscript } = setup();
  roomTranscript
    .mockResolvedValueOnce(page([]))
    .mockResolvedValueOnce(page([entry(1), entry(2)], { next_since_seq: 2 }));
  await reader.loadInitial(target);
  const chat = useChatStore();
  const send = { ...target, to: "r", content: "同一条文字", agentName: "" };
  const one = chat.addPendingEntry(send);
  const two = chat.addPendingEntry(send);
  reader.acknowledgeSend(target, two.clientSeq, "entry-2");
  await reader.refreshRoom(target);
  expect(chat.pendingOf(target).map((item) => item.clientSeq)).toEqual([one.clientSeq]);
  reader.acknowledgeSend(target, one.clientSeq, "entry-1");
  expect(chat.pendingOf(target)).toEqual([]);
  expect(useTranscriptStore().entriesOf(target)).toHaveLength(2);
});

it("retries an idle Room after a failed event read and resets from a fresh tail on reconnect", async () => {
  const { reader, roomTranscript } = setup();
  roomTranscript
    .mockResolvedValueOnce(page([entry(1)]))
    .mockRejectedValueOnce(new Error("read failed"))
    .mockResolvedValueOnce(page([entry(2)], { next_since_seq: 2 }))
    .mockResolvedValueOnce(page([entry(4)], { next_before_seq: 4, has_more: true }));
  await reader.loadInitial(target);
  reader.invalidate(target);
  await vi.advanceTimersByTimeAsync(150);
  await vi.advanceTimersByTimeAsync(999);
  expect(roomTranscript).toHaveBeenCalledTimes(2);
  await vi.advanceTimersByTimeAsync(1);
  expect(useTranscriptStore().room(target)?.nextSinceSeq).toBe(2);

  reader.pause();
  reader.resume(true);
  await vi.advanceTimersByTimeAsync(0);
  expect(roomTranscript).toHaveBeenLastCalledWith("p", "r", expect.objectContaining({ limit: 50 }));
  expect(
    useTranscriptStore()
      .entriesOf(target)
      .map(({ seq }) => seq),
  ).toEqual([4]);
  expect(useTranscriptStore().room(target)).toMatchObject({ nextSinceSeq: 4, nextBeforeSeq: 4 });
});

it("keeps a reading window until reconnect rebuilds it and fills a gap without moving the live cursor", async () => {
  const { reader, roomTranscript, turnNodes } = setup();
  const restoredHistory = deferred<RoomTranscriptView>();
  const pending = processingEntry(2);
  const settled = {
    ...pending,
    deliveries: pending.deliveries.map((item) => ({
      ...item,
      state: "completed",
      display_state: "completed",
    })),
  };
  const closed = turn("aborted", { recovery_branch_id: "recovered" });
  turnNodes.mockResolvedValue(nodePage({ turn: closed, nodes: [] }));
  roomTranscript
    .mockResolvedValueOnce(page([pending, entry(3)], { next_before_seq: 2, has_more: true }))
    .mockResolvedValueOnce(page([entry(90), entry(91)], { next_before_seq: 90, has_more: true }))
    .mockReturnValueOnce(restoredHistory.promise)
    .mockResolvedValueOnce(page([entry(92)], { next_since_seq: 92 }))
    .mockResolvedValueOnce(
      page([entry(40), entry(89)], { next_before_seq: 40, has_more: true, latest_seq: 92 }),
    )
    .mockResolvedValueOnce(
      page([entry(3), entry(4), entry(39)], { next_before_seq: 3, has_more: true, latest_seq: 92 }),
    );
  await reader.loadInitial(target);
  reader.setHistoryPosition(target, { firstSeq: 2, lastSeq: 3 });
  const store = useTranscriptStore();
  reader.pause();
  reader.resume(true);
  await vi.advanceTimersByTimeAsync(0);
  expect(store.entriesOf(target)).toEqual([pending, entry(3)]);
  expect(roomTranscript).toHaveBeenLastCalledWith(
    "p",
    "r",
    expect.objectContaining({ beforeSeq: 4 }),
  );
  restoredHistory.resolve(page([entry(1), settled, entry(3)], { turns: [closed], latest_seq: 91 }));
  await vi.advanceTimersByTimeAsync(0);
  expect(store.room(target)).toMatchObject({
    nextBeforeSeq: null,
    nextSinceSeq: 91,
    historyGap: 90,
  });
  expect(store.entriesOf(target)).toContainEqual(settled);
  expect(store.turnsOf(target)).toEqual([closed]);
  reader.invalidate(target);
  await vi.advanceTimersByTimeAsync(150);
  expect(store.room(target)).toMatchObject({ nextSinceSeq: 92, historyGap: 90 });
  await reader.loadHistoryGap(target);
  expect(store.room(target)).toMatchObject({ nextSinceSeq: 92, historyGap: 40 });
  await reader.loadHistoryGap(target);
  expect(store.room(target)).toMatchObject({
    nextBeforeSeq: null,
    nextSinceSeq: 92,
    historyGap: null,
  });
  expect(store.entriesOf(target).map(({ seq }) => seq)).toEqual([
    1, 2, 3, 4, 39, 40, 89, 90, 91, 92,
  ]);
});

it("reopens an evicted Room around its remembered history without fetching intervening pages", async () => {
  const { reader, roomTranscript } = setup();
  roomTranscript
    .mockResolvedValueOnce(page([entry(1), entry(2)]))
    .mockResolvedValueOnce(page([entry(80)], { next_before_seq: 80, has_more: true }))
    .mockResolvedValueOnce(page([entry(1), entry(2)], { latest_seq: 80 }));
  await reader.loadInitial(target);
  reader.setHistoryPosition(target, { firstSeq: 1, lastSeq: 2 });
  const store = useTranscriptStore();
  for (let index = 0; index < MAX_CACHED_TRANSCRIPTS; index += 1) {
    store.enterRoom({ ...target, roomId: `other-${index}` });
  }
  expect(store.room(target)).toBeUndefined();
  await reader.loadInitial(target);
  expect(roomTranscript.mock.calls.map(([, , options]) => options?.beforeSeq)).toEqual([
    undefined,
    undefined,
    3,
  ]);
  expect(store.entriesOf(target).map(({ seq }) => seq)).toEqual([1, 2, 80]);
  expect(store.room(target)).toMatchObject({ historyGap: 80, nextSinceSeq: 80 });
});

it("uses the server node cursor and retries a failed older-page read without losing the tail", async () => {
  const { reader, roomTranscript, turnNodes } = setup();
  const card = turn("closed");
  card.stats.steps = card.stats.node_count = 2;
  roomTranscript.mockResolvedValue(page([], { turns: [card] }));
  const tail = ActionNodeSchema.parse({ id: "last" });
  const earlier = ActionNodeSchema.parse({ id: "earlier" });
  turnNodes
    .mockResolvedValueOnce(
      nodePage(
        { turn: card, nodes: [tail] },
        {
          first_node_index: 1,
          steps_before: 1,
          next_before_node_id: "last",
        },
      ),
    )
    .mockRejectedValueOnce(new Error("temporary"))
    .mockResolvedValueOnce(nodePage({ turn: card, nodes: [earlier] }));
  await reader.loadInitial(target);
  expect(turnNodes).not.toHaveBeenCalled();
  await reader.loadTurnDetail(target, card.turn_id);
  await expect(reader.loadTurnDetail(target, card.turn_id, true)).rejects.toThrow("temporary");
  const store = useTranscriptStore();
  const scope = { projectId: target.projectId, agentId: card.agent_name, turnId: card.turn_id };
  expect(store.turnDetail(scope)?.nodes).toEqual([tail]);
  await reader.loadTurnDetail(target, card.turn_id, true);
  expect(turnNodes).toHaveBeenLastCalledWith(
    target.projectId,
    card.agent_name,
    card.turn_id,
    expect.objectContaining({ beforeNodeId: "last" }),
  );
  expect(store.turnDetail(scope)?.nodes).toEqual([earlier, tail]);
  expect(store.turnDetail(scope)?.next_before_node_id).toBeNull();
});
