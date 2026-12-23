// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

import { ObserverClient, useConnectionStore, useProjectsStore } from "@ghrah/observer-core";
import { flushPromises } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { expect, it, vi } from "vitest";
import { useObserver } from "./useObserver";

it("ignores a late recovery error after switching and clears the current error on retry", async () => {
  setActivePinia(createPinia());
  const observer = useObserver();
  const projects = useProjectsStore();
  useConnectionStore().setConnected();
  const client = new ObserverClient("ws://localhost/ws");
  let rejectOld!: (error: Error) => void;
  const slow = new Promise<never>((_, reject) => {
    rejectOld = reject;
  });
  const success = { request_id: "r", success: true };
  vi.spyOn(client, "focusProject")
    .mockReturnValueOnce(slow)
    .mockResolvedValueOnce({ ...success, success: false, error_detail: "snapshot missing" })
    .mockResolvedValueOnce(success);
  const refresh = vi.spyOn(client, "listAgents").mockResolvedValue(success);
  observer.client.value = client;
  try {
    observer.switchProject("old");
    observer.switchProject("current");
    await flushPromises();
    expect(projects.recoveryError).toBe("snapshot missing");
    rejectOld(new Error("stale failure"));
    await flushPromises();
    expect(projects.recoveryError).toBe("snapshot missing");
    observer.switchProject("current");
    await flushPromises();
    expect(projects.recoveryError).toBeNull();
    expect(refresh.mock.calls).toEqual([["current"], ["current"]]);
  } finally {
    observer.client.value = null;
  }
});
