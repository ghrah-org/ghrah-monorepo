// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

import { watch } from "vue";
import type { ObserverClient } from "./client.js";
import type { HitlRequest, useHitlStore } from "./stores/hitl.js";

interface BatchClock {
  proposed: number;
  deadline?: number;
  registering: boolean;
}

/** Observer 持有计时，Core 确认跨窗口共享的截止值并裁定每条请求。 */
export function bindHitlClock(
  client: ObserverClient,
  store: ReturnType<typeof useHitlStore>,
  ready: (request: HitlRequest) => boolean,
): () => void {
  const batches = new Map<string, BatchClock>();
  const expiring = new Set<string>();
  const scheduler = globalThis as unknown as {
    setInterval(callback: () => void, ms: number): unknown;
    clearInterval(timer: unknown): void;
  };
  let timer: unknown;
  let disposed = false;

  async function expire(request: HitlRequest) {
    const id = request.promiseId;
    if (expiring.has(id)) return;
    expiring.add(id);
    try {
      const reply = await client.sendHitlResponse(id, false, undefined, {
        decision_kind: "timeout",
      });
      const data = reply?.data as Record<string, unknown> | undefined;
      if (
        !disposed &&
        reply?.success &&
        (data?.resolved === true || data?.status === "already_resolved")
      ) {
        store.removeRequest(id);
      }
    } catch {
      // 下次检查只重试仍待裁定的请求。
    } finally {
      expiring.delete(id);
    }
  }

  async function register(request: HitlRequest, clock: BatchClock) {
    clock.registering = true;
    try {
      const reply = await client.sendHitlResponse(request.promiseId, false, undefined, {
        decision_kind: "start_clock",
        client_deadline_ms: clock.proposed,
      });
      if (!reply?.success || disposed) return;
      const data = reply.data as Record<string, unknown> | undefined;
      const deadline = data?.client_deadline_ms;
      if (
        typeof deadline === "number" &&
        Number.isSafeInteger(deadline) &&
        deadline >= 0 &&
        deadline <= 253402300799999
      ) {
        clock.deadline = deadline;
      } else if (data?.status === "already_resolved") {
        store.removeRequest(request.promiseId);
      }
    } catch {
      // 保留首次提出的时间，重连与重试不会续时。
    } finally {
      clock.registering = false;
    }
  }

  function tick() {
    const now = Date.now();
    const active = new Set<string>();
    for (const request of store.pendingRequests) {
      const { batchId, waitTimeout } = request;
      if (!batchId || waitTimeout == null) continue;
      const key = JSON.stringify([request.projectId, request.agentId, batchId]);
      active.add(key);
      let clock = batches.get(key);
      if (!clock) {
        clock = {
          proposed: Math.min(253402300799999, now + Math.ceil(waitTimeout * 1000)),
          registering: false,
        };
        batches.set(key, clock);
      }
      if (!ready(request)) continue;
      if (clock.deadline === undefined) {
        if (!clock.registering) void register(request, clock);
      } else {
        request.deadline = new Date(clock.deadline).toISOString();
        if (now >= clock.deadline) void expire(request);
      }
    }
    for (const key of batches.keys()) {
      if (!active.has(key)) batches.delete(key);
    }
    if (!active.size && timer !== undefined) {
      scheduler.clearInterval(timer);
      timer = undefined;
    } else if (active.size && timer === undefined) {
      timer = scheduler.setInterval(tick, 500);
    }
  }

  const stop = watch(() => store.pendingRequests.map(({ promiseId }) => promiseId), tick, {
    immediate: true,
  });
  return () => {
    disposed = true;
    stop();
    if (timer !== undefined) scheduler.clearInterval(timer);
  };
}
