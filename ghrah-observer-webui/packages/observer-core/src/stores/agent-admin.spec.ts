// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

import {
  AgentAdminViewSchema,
  AgentListViewSchema,
  AgentSummaryViewSchema,
  type AgentAdminView,
  type AgentSummaryView,
} from "@ghrah/protocol";
import { createPinia, setActivePinia } from "pinia";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { setAgentControlClientFactory } from "../agent-client.js";
import type { AgentControlClient } from "../agent-control.js";
import { HttpError } from "../http.js";
import { useAgentAdminStore } from "./agent-admin.js";

function summary(projectId: string, agentId: string, name: string): AgentSummaryView {
  return AgentSummaryViewSchema.parse({
    project_id: projectId,
    specification: {
      agent_id: agentId,
      name,
      cluster_id: "local",
      prompt: { digest: "sha256:abc", size_bytes: name.length },
      desired_state: "running",
      runtime_status: "running",
      project_version: 3,
    },
    runtime: { availability: "online" },
    ability: { revision: 4, state: "running" },
  });
}

function detail(
  projectId: string,
  agentId: string,
  overrides: { systemPrompt?: string; abilityUnavailable?: string | null } = {},
): AgentAdminView {
  return AgentAdminViewSchema.parse({
    project_id: projectId,
    specification: {
      agent_id: agentId,
      name: agentId,
      cluster_id: "local",
      prompt: { digest: "sha256:abc", size_bytes: 11 },
      desired_state: "running",
      runtime_status: "running",
      project_version: 3,
      system_prompt: overrides.systemPrompt ?? "be precise",
    },
    runtime: { availability: "online" },
    ability: overrides.abilityUnavailable ? null : { revision: 4, state: "running" },
    ability_unavailable: overrides.abilityUnavailable ?? null,
    effective: "next_start",
  });
}

const listView = AgentListViewSchema.parse({
  project_id: "p1",
  agents: [summary("p1", "a1", "Ada")],
});
const detailView = detail("p1", "a1");

function control(overrides: Partial<AgentControlClient> = {}): AgentControlClient {
  return {
    list: vi.fn(async () => listView),
    agent: vi.fn(async () => detailView),
    ...overrides,
  };
}

describe("useAgentAdminStore", () => {
  beforeEach(() => setActivePinia(createPinia()));
  afterEach(() => setAgentControlClientFactory(null));

  it("stores the list and the detail, including the system prompt", async () => {
    const list = vi.fn(async () => listView);
    const agent = vi.fn(async () => detailView);
    setAgentControlClientFactory(() => control({ list, agent }));
    const store = useAgentAdminStore();

    await store.loadList("p1");
    await store.loadDetail("p1", "a1");

    expect(list).toHaveBeenCalledTimes(1);
    expect(agent).toHaveBeenCalledWith("a1");
    expect(store.listRecord("p1")?.agents.map((item) => item.specification.name)).toEqual(["Ada"]);
    expect(store.listRecord("p1")?.failed).toBe(false);
    expect(store.listRecord("p1")?.loadedAt).not.toBeNull();
    expect(store.detailRecord("p1", "a1")?.view?.specification.system_prompt).toBe("be precise");
    expect(store.detailRecord("p1", "a1")?.view?.effective).toBe("next_start");
  });

  it("keeps a successful read when the ability summary is unavailable", async () => {
    const view = detail("p1", "a1", { abilityUnavailable: "summary failed" });
    setAgentControlClientFactory(() => control({ agent: vi.fn(async () => view) }));
    const store = useAgentAdminStore();
    await store.loadDetail("p1", "a1");
    const record = store.detailRecord("p1", "a1");
    expect(record?.failed).toBe(false);
    expect(record?.failureKind).toBeNull();
    expect(record?.view?.ability).toBeNull();
    expect(record?.view?.ability_unavailable).toBe("summary failed");
  });

  it("classifies a missing agent without dropping the previous snapshot", async () => {
    const agent = vi.fn(async () => detailView);
    setAgentControlClientFactory(() => control({ agent }));
    const store = useAgentAdminStore();
    await store.loadDetail("p1", "a1");
    const loadedAt = store.detailRecord("p1", "a1")?.loadedAt;

    agent.mockRejectedValueOnce(
      new HttpError({ code: "not_found", status: 404, message: "Agent 不存在：a1" }),
    );
    await store.loadDetail("p1", "a1");

    const record = store.detailRecord("p1", "a1");
    expect(record?.failed).toBe(true);
    expect(record?.failureKind).toBe("missing");
    expect(record?.errorMessage).toBe("Agent 不存在：a1");
    expect(record?.view?.specification.system_prompt).toBe("be precise");
    expect(record?.loadedAt).toBe(loadedAt);
  });

  it("classifies a disabled management API as unavailable and leaves the list empty", async () => {
    setAgentControlClientFactory(() =>
      control({
        list: vi.fn(async () =>
          Promise.reject(
            new HttpError({
              code: "capability_unavailable",
              status: 503,
              message: "观测端能力管理面未启用",
            }),
          ),
        ),
      }),
    );
    const store = useAgentAdminStore();
    await store.loadList("p1");
    const record = store.listRecord("p1");
    expect(record?.failed).toBe(true);
    expect(record?.failureKind).toBe("unavailable");
    expect(record?.agents).toEqual([]);
    expect(record?.loadedAt).toBeNull();
  });

  it("classifies a network failure as unreachable", async () => {
    setAgentControlClientFactory(() =>
      control({
        agent: vi.fn(async () =>
          Promise.reject(
            new HttpError({ code: "unavailable", status: 0, message: "管理面请求失败：network" }),
          ),
        ),
      }),
    );
    const store = useAgentAdminStore();
    await store.loadDetail("p1", "a1");
    const record = store.detailRecord("p1", "a1");
    expect(record?.failureKind).toBe("unreachable");
    expect(record?.view).toBeNull();
    expect(record?.loadedAt).toBeNull();
  });

  it("keeps one detail read in flight and follows it with a single queued read", async () => {
    const pending: Array<(value: AgentAdminView) => void> = [];
    const agent = vi.fn(
      () =>
        new Promise<AgentAdminView>((resolve) => {
          pending.push(resolve);
        }),
    );
    setAgentControlClientFactory(() => control({ agent }));
    const store = useAgentAdminStore();
    const first = store.loadDetail("p1", "a1");
    const second = store.loadDetail("p1", "a1");
    const third = store.loadDetail("p1", "a1");

    await vi.waitFor(() => expect(agent).toHaveBeenCalledTimes(1));
    const resolveFirst = pending[0];
    if (!resolveFirst) throw new Error("missing in-flight read");
    resolveFirst(detailView);
    await first;

    await vi.waitFor(() => expect(agent).toHaveBeenCalledTimes(2));
    const resolveFollowUp = pending[1];
    if (!resolveFollowUp) throw new Error("missing follow-up read");
    resolveFollowUp(detailView);
    await Promise.all([second, third]);
    expect(agent).toHaveBeenCalledTimes(2);
    expect(store.detailRecord("p1", "a1")?.loadedAt).not.toBeNull();
  });

  it("drops an in-flight detail when the agent is cleared", async () => {
    const pending: Array<(value: AgentAdminView) => void> = [];
    const agent = vi.fn(
      () =>
        new Promise<AgentAdminView>((resolve) => {
          pending.push(resolve);
        }),
    );
    setAgentControlClientFactory(() => control({ agent }));
    const store = useAgentAdminStore();
    const loading = store.loadDetail("p1", "a1");
    await vi.waitFor(() => expect(agent).toHaveBeenCalledTimes(1));

    store.clearAgent("p1", "a1");
    const resolveRead = pending[0];
    if (!resolveRead) throw new Error("missing in-flight read");
    resolveRead(detailView);
    await loading;
    expect(store.detailRecord("p1", "a1")).toBeNull();
  });

  it("clears one project without touching another", async () => {
    const otherList = AgentListViewSchema.parse({
      project_id: "p2",
      agents: [summary("p2", "b1", "Bea")],
    });
    const list = vi.fn(async () => listView);
    setAgentControlClientFactory((projectId) =>
      control({
        list: projectId === "p2" ? vi.fn(async () => otherList) : list,
        agent: vi.fn(async (agentId: string) => detail(projectId, agentId)),
      }),
    );
    const store = useAgentAdminStore();
    await store.loadList("p1");
    await store.loadList("p2");
    await store.loadDetail("p1", "a1");
    await store.loadDetail("p2", "b1");

    store.clearProject("p1");
    expect(store.listRecord("p1")).toBeNull();
    expect(store.detailRecord("p1", "a1")).toBeNull();
    expect(store.listRecord("p2")?.agents.map((item) => item.specification.agent_id)).toEqual([
      "b1",
    ]);
    expect(store.detailRecord("p2", "b1")?.view?.specification.agent_id).toBe("b1");
  });

  it("clears one agent detail and leaves the project list in place", async () => {
    setAgentControlClientFactory(() => control());
    const store = useAgentAdminStore();
    await store.loadList("p1");
    await store.loadDetail("p1", "a1");
    store.clearAgent("p1", "a1");
    expect(store.detailRecord("p1", "a1")).toBeNull();
    expect(store.listRecord("p1")?.agents).toHaveLength(1);
  });

  it("marks only a loaded record stale and clears that flag after a successful reread", async () => {
    setAgentControlClientFactory(() => control());
    const store = useAgentAdminStore();
    store.markListStale("p1");
    store.markDetailStale("p1", "a1");
    expect(store.listRecord("p1")).toBeNull();
    expect(store.detailRecord("p1", "a1")).toBeNull();

    await store.loadList("p1");
    await store.loadDetail("p1", "a1");
    store.markListStale("p1");
    store.markDetailStale("p1", "a1");
    expect(store.listRecord("p1")?.stale).toBe(true);
    expect(store.detailRecord("p1", "a1")?.stale).toBe(true);

    await store.loadList("p1");
    await store.loadDetail("p1", "a1");
    expect(store.listRecord("p1")?.stale).toBe(false);
    expect(store.detailRecord("p1", "a1")?.stale).toBe(false);
  });

  it("reads the list and a detail at the same time", async () => {
    const pending: Array<() => void> = [];
    const list = vi.fn(
      () =>
        new Promise<typeof listView>((resolve) => {
          pending.push(() => resolve(listView));
        }),
    );
    const agent = vi.fn(
      () =>
        new Promise<AgentAdminView>((resolve) => {
          pending.push(() => resolve(detailView));
        }),
    );
    setAgentControlClientFactory(() => control({ list, agent }));
    const store = useAgentAdminStore();
    const listing = store.loadList("p1");
    const reading = store.loadDetail("p1", "a1");
    await vi.waitFor(() => expect(pending).toHaveLength(2));
    expect(list).toHaveBeenCalledTimes(1);
    expect(agent).toHaveBeenCalledTimes(1);
    pending.splice(0).forEach((resolve) => resolve());
    await Promise.all([listing, reading]);
    expect(store.listRecord("p1")?.loadedAt).not.toBeNull();
    expect(store.detailRecord("p1", "a1")?.loadedAt).not.toBeNull();
  });

  it("does not expose agent resource writes", () => {
    setAgentControlClientFactory(() => control());
    const store = useAgentAdminStore() as unknown as Record<string, unknown>;
    expect(store.create).toBeUndefined();
    expect(store.patch).toBeUndefined();
    expect(store.delete).toBeUndefined();
    expect(store.desiredState).toBeUndefined();
  });
});
