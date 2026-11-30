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
  ability: "fixtures.demo@0.1.0",
  target_skill: "demo",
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

  it("loads tasks with the api base override", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse({ root: "/root" }))
      .mockResolvedValueOnce(
        jsonResponse({ items: [SUMMARY], next_cursor: null, has_more: false }),
      );
    vi.stubGlobal("fetch", fetchMock);

    const quality = useQualityCheck();
    await quality.connect();

    expect(fetchMock.mock.calls[0]?.[0]).toBe(`${BASE}/api/v1/quality/config`);
    expect(fetchMock.mock.calls[1]?.[0]).toBe(`${BASE}/api/v1/quality/tasks?limit=100`);
    expect(quality.root.value).toBe("/root");
    expect(quality.tasks.value).toHaveLength(1);
    expect(quality.connected.value).toBe(true);
  });

  it("scopes the list and the created task to the project", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse({ root: "/root" }))
      .mockResolvedValueOnce(jsonResponse({ items: [SUMMARY], next_cursor: null, has_more: false }))
      .mockResolvedValueOnce(jsonResponse({ check_id: "abc12345", state: "pending" }, 201))
      .mockResolvedValueOnce(
        jsonResponse({ items: [SUMMARY], next_cursor: null, has_more: false }),
      );
    vi.stubGlobal("fetch", fetchMock);

    const quality = useQualityCheck();
    await quality.connect("p1");
    expect(String(fetchMock.mock.calls[1]?.[0])).toContain("project_id=p1");

    await quality.create({
      package: "/pkg",
      skill: null,
      model_endpoint: null,
      max_turns: null,
      max_tool_calls: null,
      auto_start: false,
    });
    const call = fetchMock.mock.calls[2];
    const init = call?.[1] as RequestInit | undefined;
    const posted = JSON.parse(String(init?.body ?? "{}"));
    expect(posted.project_id).toBe("p1");
  });

  it("creates a task and refreshes the list", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse({ check_id: "abc12345", state: "pending" }, 201))
      .mockResolvedValueOnce(
        jsonResponse({ items: [SUMMARY], next_cursor: null, has_more: false }),
      );
    vi.stubGlobal("fetch", fetchMock);

    const quality = useQualityCheck();
    const created = await quality.create({
      package: "/pkg",
      skill: null,
      model_endpoint: null,
      max_turns: 12,
      max_tool_calls: 40,
      auto_start: false,
    });

    const init = fetchMock.mock.calls[0]?.[1] as RequestInit;
    expect(init.method).toBe("POST");
    expect(JSON.parse(String(init.body))).toMatchObject({ package: "/pkg", auto_start: false });
    expect(created?.check_id).toBe("abc12345");
    expect(quality.tasks.value).toHaveLength(1);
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
