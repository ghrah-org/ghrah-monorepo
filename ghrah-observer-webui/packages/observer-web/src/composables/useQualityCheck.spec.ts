// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

// @vitest-environment happy-dom

import { beforeEach, describe, expect, it, vi } from "vitest";
import { useQualityCheck } from "./useQualityCheck";

const BASE = "http://quality.test";

function jsonResponse(payload: unknown, status = 200): Response {
  return new Response(JSON.stringify(payload), {
    status,
    headers: { "content-type": "application/json" },
  });
}

const SUMMARY = {
  check_id: "abc12345",
  state: "pending",
  package: "/pkg",
  ability: "research.research@0.1.0",
  target_skill: "research",
  project_id: "p1",
  verdict: null,
  created_at: "2026-01-01T00:00:00Z",
  finished_at: null,
  error: "",
  attempts: 0,
};

const STATUS = {
  check_id: "abc12345",
  state: "running",
  progress: { items_total: 6, items_done: 2, current: "turn 2" },
  created_at: "2026-01-01T00:00:00Z",
  started_at: "2026-01-01T00:00:01Z",
  finished_at: null,
  owner_pid: 1,
  attempts: 0,
  engine: { turns: 2, tool_calls: 3, input_tokens: 10, output_tokens: 5, model: "fake" },
  error: null,
};

describe("useQualityCheck", () => {
  beforeEach(() => {
    window.history.replaceState({}, "", `/?api=${BASE}`);
    vi.restoreAllMocks();
  });

  it("loads tasks scoped to the project", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse({ root: "/root" }))
      .mockResolvedValueOnce(
        jsonResponse({ items: [SUMMARY], next_cursor: null, has_more: false }),
      );
    vi.stubGlobal("fetch", fetchMock);

    const quality = useQualityCheck();
    await quality.connect("p1");

    expect(fetchMock.mock.calls[0]?.[0]).toBe(`${BASE}/api/v1/quality/config`);
    expect(String(fetchMock.mock.calls[1]?.[0])).toContain("project_id=p1");
    expect(quality.tasks.value).toHaveLength(1);
    expect(quality.connected.value).toBe(true);
  });

  it("creates a task with the ability identity and project", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse({ root: "/root" }))
      .mockResolvedValueOnce(jsonResponse({ items: [], next_cursor: null, has_more: false }))
      .mockResolvedValueOnce(jsonResponse({ check_id: "abc12345", state: "pending" }, 201))
      .mockResolvedValueOnce(
        jsonResponse({ items: [SUMMARY], next_cursor: null, has_more: false }),
      );
    vi.stubGlobal("fetch", fetchMock);

    const quality = useQualityCheck();
    await quality.connect("p1");
    const created = await quality.create({
      ability: "research.research",
      ability_version: "0.1.0",
      skill: "research",
      model_endpoint: "glm-5.3",
      max_turns: 12,
      max_tool_calls: 40,
      auto_start: false,
    });

    const call = fetchMock.mock.calls[2];
    const posted = JSON.parse(String((call?.[1] as RequestInit).body));
    expect(posted).toMatchObject({
      ability: "research.research",
      ability_version: "0.1.0",
      skill: "research",
      model_endpoint: "glm-5.3",
      project_id: "p1",
      auto_start: false,
    });
    expect(created?.check_id).toBe("abc12345");
  });

  it("loads model endpoints and skill options", async () => {
    const fetchMock = vi.fn((url: string) => {
      if (String(url).includes("/agentconf/endpoints")) {
        return Promise.resolve(
          jsonResponse({
            endpoints: [
              {
                id: "e1",
                name: "glm-5.3",
                model_name: "glm-5.3",
                provider_name: "provider",
                api_format: "openai.chat_completions",
              },
            ],
          }),
        );
      }
      return Promise.resolve(
        jsonResponse({
          groups: [
            {
              full_name: "research.research",
              title: "research",
              skills: ["research"],
              latest_version: "0.1.0",
              versions: [{ version: "0.1.0", is_latest: true, origin: "installed" }],
            },
            {
              namespace: "skill-distiller",
              name: null,
              full_name: "skill-distiller",
              title: "Skill Distiller",
              skills: ["skill-distiller"],
              latest_version: "0.1.0",
              versions: [{ version: "0.1.0", is_latest: true, origin: "installed" }],
            },
            {
              full_name: "demo.commit_lint",
              title: "Commit Lint",
              skills: [],
              latest_version: "0.1.0",
              versions: [{ version: "0.1.0", is_latest: true, origin: "installed" }],
            },
          ],
        }),
      );
    });
    vi.stubGlobal("fetch", fetchMock);

    const quality = useQualityCheck();
    const endpoints = await quality.loadEndpoints();
    const skills = await quality.loadSkills();

    expect(endpoints[0]?.name).toBe("glm-5.3");
    expect(skills).toEqual([
      {
        ability: "research.research",
        identity: "research.research",
        version: "0.1.0",
        title: "research",
        skill: "research",
        origin: "installed",
      },
      {
        ability: "skill-distiller",
        identity: "skill-distiller.skill-distiller",
        version: "0.1.0",
        title: "Skill Distiller",
        skill: "skill-distiller",
        origin: "installed",
      },
    ]);
  });

  it("starts a task and stores the returned status", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse(STATUS, 202))
      .mockResolvedValueOnce(
        jsonResponse({
          items: [{ ...SUMMARY, state: "running" }],
          next_cursor: null,
          has_more: false,
        }),
      );
    vi.stubGlobal("fetch", fetchMock);

    const quality = useQualityCheck();
    const ok = await quality.start("abc12345");

    expect(ok).toBe(true);
    expect(fetchMock.mock.calls[0]?.[0]).toBe(`${BASE}/api/v1/quality/tasks/abc12345/start`);
    expect(quality.statuses.value.abc12345?.progress.items_done).toBe(2);
  });

  it("maps domain errors to code and detail", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        jsonResponse({ detail: { code: "not_ready", detail: "task is running" } }, 409),
      )
      .mockResolvedValueOnce(jsonResponse({ items: [], next_cursor: null, has_more: false }));
    vi.stubGlobal("fetch", fetchMock);

    const quality = useQualityCheck();
    const ok = await quality.start("abc12345");

    expect(ok).toBe(false);
    expect(quality.error.value).toBe("task is running");
  });
});
