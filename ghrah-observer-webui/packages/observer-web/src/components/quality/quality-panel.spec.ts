// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

// @vitest-environment happy-dom

import { useProjectsStore } from "@ghrah/observer-core";
import { mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";
import QualityPanel from "./quality-panel.vue";

const BASE = "http://quality.test";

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

const ENDPOINTS = {
  endpoints: [
    {
      id: "e1",
      name: "glm-5.3",
      model_name: "glm-5.3",
      provider_name: "provider",
      api_format: "openai.chat_completions",
    },
  ],
};

const GROUPS = {
  groups: [
    {
      full_name: "research.research",
      namespace: "research",
      name: "research",
      title: "research",
      skills: ["research"],
      latest_version: "0.1.0",
      versions: [{ version: "0.1.0", is_latest: true, origin: "installed", skills: ["research"] }],
    },
  ],
};

function json(payload: unknown, status = 200): Response {
  return new Response(JSON.stringify(payload), {
    status,
    headers: { "content-type": "application/json" },
  });
}

function stubApi(created = false, failed = false, running = false): ReturnType<typeof vi.fn> {
  const createdTask = { ...SUMMARY, check_id: "newid999" };
  const listed = running
    ? [{ ...SUMMARY, state: "running" }]
    : failed
      ? [{ ...SUMMARY, state: "failed" }]
      : [SUMMARY];
  const mock = vi.fn((url: string, init?: RequestInit) => {
    const target = String(url);
    if (target.endsWith("/api/v1/quality/config")) return Promise.resolve(json({ root: "/root" }));
    if (target.includes("/api/v1/agentconf/endpoints")) return Promise.resolve(json(ENDPOINTS));
    if (target.includes("/api/v1/ability-package-groups")) return Promise.resolve(json(GROUPS));
    if (target.includes("/cancel") && init?.method === "POST") {
      return Promise.resolve(
        json({ check_id: "abc12345", state: "cancelled", progress: {}, engine: {} }, 202),
      );
    }
    if (target.includes("/start") && init?.method === "POST") {
      return Promise.resolve(
        json({ check_id: "abc12345", state: "queued", progress: {}, engine: {} }, 202),
      );
    }
    if (target.includes("/api/v1/quality/tasks") && init?.method === "POST") {
      return Promise.resolve(json({ check_id: "newid999", state: "pending" }, 201));
    }
    if (target.includes("/api/v1/quality/tasks")) {
      return Promise.resolve(
        json({
          items: created ? [createdTask, ...listed] : listed,
          next_cursor: null,
          has_more: false,
        }),
      );
    }
    return Promise.resolve(json({}));
  });
  vi.stubGlobal("fetch", mock);
  return mock;
}

function activateProject(projectId = "p1"): void {
  const projects = useProjectsStore();
  projects.setProjectsFromList([
    { project_id: projectId, name: "Project One", archived_at: null } as never,
  ]);
  projects.setActiveProject(projectId);
}

describe("QualityPanel", () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    window.history.replaceState({}, "", `/?api=${BASE}`);
    vi.restoreAllMocks();
  });

  it("asks for a project before loading anything", async () => {
    const fetchMock = stubApi();
    const wrapper = mount(QualityPanel, { props: { projectId: "" } });
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(wrapper.text()).toContain("Select a project to view its quality checks.");
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("loads the project's tasks and renders the list", async () => {
    activateProject();
    stubApi();
    const wrapper = mount(QualityPanel, { props: { projectId: "p1" } });
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(wrapper.findAll(".quality-row")).toHaveLength(1);
    expect(wrapper.text()).toContain("research");
  });

  it("offers retry for a failed task and posts to start", async () => {
    activateProject();
    const fetchMock = stubApi(false, true);
    const wrapper = mount(QualityPanel, { props: { projectId: "p1" } });
    await new Promise((resolve) => setTimeout(resolve, 0));

    const retry = wrapper.findAll("button").find((button) => button.text().includes("Retry"));
    expect(retry).toBeTruthy();
    await retry?.trigger("click");
    await new Promise((resolve) => setTimeout(resolve, 0));

    expect(
      fetchMock.mock.calls.some(
        ([url, init]) => String(url).includes("/start") && init?.method === "POST",
      ),
    ).toBe(true);
    expect(wrapper.text()).toContain("retrying from scratch");
  });

  it("stops a running task and shows the stopped hint", async () => {
    activateProject();
    const fetchMock = stubApi(false, false, true);
    const wrapper = mount(QualityPanel, { props: { projectId: "p1" } });
    await new Promise((resolve) => setTimeout(resolve, 0));

    const stop = wrapper.findAll("button").find((button) => button.text().includes("Stop task"));
    expect(stop).toBeTruthy();
    await stop?.trigger("click");
    await new Promise((resolve) => setTimeout(resolve, 0));

    expect(
      fetchMock.mock.calls.some(
        ([url, init]) => String(url).includes("/cancel") && init?.method === "POST",
      ),
    ).toBe(true);
    expect(wrapper.text()).toContain("stopped");
  });

  it("responds immediately while the start request is still in flight", async () => {
    activateProject();
    const base = stubApi(false, true);
    const baseFetch = base as unknown as (url: string, init?: RequestInit) => Promise<Response>;
    let resolveStart!: (response: Response) => void;
    const pending = new Promise<Response>((resolve) => {
      resolveStart = resolve;
    });
    vi.stubGlobal(
      "fetch",
      vi.fn((url: string, init?: RequestInit) =>
        String(url).includes("/start") ? pending : baseFetch(url, init),
      ),
    );

    const wrapper = mount(QualityPanel, { props: { projectId: "p1" } });
    await new Promise((resolve) => setTimeout(resolve, 0));

    const retry = wrapper.findAll("button").find((button) => button.text().includes("Retry"));
    await retry?.trigger("click");

    // 后端还没返回：按钮文案、flash、列表状态都已经先动了。
    expect(wrapper.text()).toContain("Retrying…");
    expect(wrapper.text()).toContain("Retrying task");
    expect(wrapper.text()).toContain("Queued");

    resolveStart(json({ check_id: "abc12345", state: "queued", progress: {}, engine: {} }, 202));
    await new Promise((resolve) => setTimeout(resolve, 0));
  });

  it("does not offer retry for a cancelled task", async () => {
    activateProject();
    vi.stubGlobal(
      "fetch",
      vi.fn((url: string) => {
        const target = String(url);
        if (target.endsWith("/api/v1/quality/config"))
          return Promise.resolve(json({ root: "/root" }));
        if (target.includes("/api/v1/quality/tasks")) {
          return Promise.resolve(
            json({
              items: [{ ...SUMMARY, state: "cancelled" }],
              next_cursor: null,
              has_more: false,
            }),
          );
        }
        return Promise.resolve(json({}));
      }),
    );

    const wrapper = mount(QualityPanel, { props: { projectId: "p1" } });
    await new Promise((resolve) => setTimeout(resolve, 0));

    expect(wrapper.findAll("button").some((button) => button.text().includes("Retry"))).toBe(false);
  });

  it("creates a task from the dialog and refreshes the list", async () => {
    activateProject();
    const fetchMock = stubApi(true);
    const wrapper = mount(QualityPanel, { props: { projectId: "p1" } });
    await new Promise((resolve) => setTimeout(resolve, 0));

    await wrapper
      .findAll("button")
      .find((button) => button.text().includes("New task"))
      ?.trigger("click");
    await new Promise((resolve) => setTimeout(resolve, 0));

    const dialog = wrapper.findComponent({ name: "QualityCreateDialog" });
    expect(dialog.exists()).toBe(true);
    await dialog.find(".quality-ability-row").trigger("click");
    await dialog.find(".quality-skill-row").trigger("click");
    await dialog.find(".base-modal-footer .ui-button-primary").trigger("click");
    await new Promise((resolve) => setTimeout(resolve, 0));

    const post = fetchMock.mock.calls.find(
      ([url, init]) => String(url).includes("/api/v1/quality/tasks") && init?.method === "POST",
    );
    const body = JSON.parse(String((post?.[1] as RequestInit).body));
    expect(body).toMatchObject({
      ability: "research.research",
      ability_version: "0.1.0",
      skill: "research",
      model_endpoint: "glm-5.3",
      project_id: "p1",
      auto_start: false,
    });
    expect(wrapper.findComponent({ name: "QualityCreateDialog" }).exists()).toBe(false);
    expect(wrapper.text()).toContain("Task newid999 created");
  });
});
