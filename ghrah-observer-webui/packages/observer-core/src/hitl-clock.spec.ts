// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

import { createPinia, setActivePinia } from "pinia";
import { describe, expect, it, vi } from "vitest";
import { nextTick } from "vue";
import type { ObserverClient } from "./client.js";
import { bindHitlClock } from "./hitl-clock.js";
import { useHitlStore } from "./stores/hitl.js";

describe("Observer HITL clock", () => {
  it("shares an acknowledged deadline and reports timeout only after reconciliation", async () => {
    vi.useFakeTimers({ now: 10_000 });
    setActivePinia(createPinia());
    const store = useHitlStore();
    const add = (id: string, batch: string, wait: number | null) =>
      store.onHitlRequest({
        promise_id: id,
        project_id: "p",
        agent_id: "a",
        agent_name: "agent",
        batch_id: batch,
        wait_timeout: wait,
        ability_name: "tool",
        tool_args: {},
        context: {},
        reason: "",
      });
    let ready = true;
    const send = vi.fn<ObserverClient["sendHitlResponse"]>();
    send.mockImplementation(async (_id, _approved, _reason, feedback) => {
      const data =
        feedback?.decision_kind === "start_clock"
          ? { client_deadline_ms: feedback.client_deadline_ms - 1000 }
          : { resolved: true };
      return { request_id: _id, success: true, data, error: null };
    });
    const stop = bindHitlClock(
      { sendHitlResponse: send } as unknown as ObserverClient,
      store,
      () => ready,
    );
    try {
      add("one", "batch", 4);
      await nextTick();
      await vi.advanceTimersByTimeAsync(1000);
      add("late", "batch", 4);
      add("unlimited", "another", null);
      await nextTick();
      expect(
        store.pendingRequests
          .filter((request) => request.batchId === "batch")
          .map((request) => request.deadline),
      ).toEqual([new Date(13_000).toISOString(), new Date(13_000).toISOString()]);
      ready = false;
      await vi.advanceTimersByTimeAsync(4000);
      expect(send.mock.calls.map((call) => call[3]?.decision_kind)).toEqual(["start_clock"]);
      ready = true;
      await vi.advanceTimersByTimeAsync(500);
      expect(send.mock.calls.map(([id, , , feedback]) => [id, feedback?.decision_kind])).toEqual([
        ["one", "start_clock"],
        ["one", "timeout"],
        ["late", "timeout"],
      ]);
      expect(store.pendingRequests.map(({ promiseId }) => promiseId)).toEqual(["unlimited"]);
    } finally {
      stop();
      vi.useRealTimers();
    }
  });
});
