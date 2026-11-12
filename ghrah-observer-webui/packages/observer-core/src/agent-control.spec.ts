// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

import { AgentAdminViewSchema, AgentListViewSchema } from "@ghrah/protocol";
import { describe, expect, it, vi } from "vitest";

import { createAgentControlClient } from "./agent-control.js";
import { HttpClient, type HttpFetch, type HttpFetchResponse } from "./http.js";

const projectId = "p1";
const agentId = "a1";

const listBody = {
  project_id: projectId,
  agents: [
    {
      project_id: projectId,
      specification: {
        agent_id: agentId,
        name: "Ada",
        cluster_id: "local",
        prompt: { digest: "sha256:abc", size_bytes: 4 },
        desired_state: "running",
        runtime_status: "running",
        project_version: 3,
      },
      runtime: { availability: "online" },
    },
  ],
};

const detailBody = {
  project_id: projectId,
  specification: {
    agent_id: agentId,
    name: "Ada",
    cluster_id: "local",
    prompt: { digest: "sha256:abc", size_bytes: 11 },
    desired_state: "stopped",
    runtime_status: "stopped",
    project_version: 3,
    system_prompt: "be precise",
  },
  runtime: { availability: "offline" },
  effective: "stored",
};

function jsonResponse(body: unknown, status = 200): HttpFetchResponse {
  return {
    ok: status >= 200 && status < 300,
    status,
    headers: {
      get: (name: string) =>
        name.toLowerCase() === "content-type" ? "application/json; charset=utf-8" : null,
    },
    json: async () => JSON.parse(JSON.stringify(body)),
    text: async () => JSON.stringify(body),
  };
}

function clientWith(fetchImpl: HttpFetch) {
  return createAgentControlClient(
    new HttpClient({ baseUrl: "http://localhost:4112", fetchImpl }),
    { projectId },
  );
}

describe("AgentControlClient", () => {
  it("reads the list and rejects a response for another project", async () => {
    const fetchImpl = vi.fn<HttpFetch>().mockResolvedValue(jsonResponse(listBody));
    const client = clientWith(fetchImpl);
    await expect(client.list()).resolves.toEqual(AgentListViewSchema.parse(listBody));
    expect(fetchImpl.mock.calls[0]?.[0]).toBe(
      `http://localhost:4112/api/v1/projects/${projectId}/agents`,
    );

    fetchImpl.mockResolvedValueOnce(
      jsonResponse({ ...listBody, project_id: "other", agents: [] }),
    );
    await expect(client.list()).rejects.toThrow("Agent control target mismatch");

    fetchImpl.mockResolvedValueOnce(
      jsonResponse({
        ...listBody,
        agents: [{ ...listBody.agents[0], project_id: "other" }],
      }),
    );
    await expect(client.list()).rejects.toThrow("Agent control target mismatch");
  });

  it("reads one agent and rejects a specification for someone else", async () => {
    const fetchImpl = vi.fn<HttpFetch>().mockResolvedValue(jsonResponse(detailBody));
    const client = clientWith(fetchImpl);
    await expect(client.agent(agentId)).resolves.toEqual(AgentAdminViewSchema.parse(detailBody));
    expect(fetchImpl.mock.calls[0]?.[0]).toBe(
      `http://localhost:4112/api/v1/projects/${projectId}/agents/${agentId}`,
    );

    fetchImpl.mockResolvedValueOnce(
      jsonResponse({
        ...detailBody,
        specification: { ...detailBody.specification, agent_id: "other" },
      }),
    );
    await expect(client.agent(agentId)).rejects.toThrow("Agent control target mismatch");
  });

  it("rejects an invalid id before sending a request", async () => {
    const fetchImpl = vi.fn<HttpFetch>();
    const client = clientWith(fetchImpl);
    await expect(client.agent("bad id")).rejects.toThrow();
    expect(() =>
      createAgentControlClient(new HttpClient({ baseUrl: "http://localhost:4112", fetchImpl }), {
        projectId: "bad id",
      }),
    ).toThrow();
    expect(fetchImpl).not.toHaveBeenCalled();
  });

  it("exposes only the read methods", () => {
    const client = clientWith(vi.fn<HttpFetch>());
    expect(Object.keys(client).sort()).toEqual(["agent", "list"]);
  });
});
