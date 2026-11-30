// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

// @vitest-environment happy-dom

import { useProjectsStore } from "@ghrah/observer-core";
import { mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";
import QualityCheck from "./quality-check.vue";

const BASE = "http://quality.test";

const SUMMARY = {
  check_id: "abc12345",
  state: "pending",
  package: "/pkg",
  ability: "fixtures.demo@0.1.0",
  target_skill: "demo",
  project_id: "p1",
  verdict: null,
  created_at: "2026-01-01T00:00:00Z",
  finished_at: null,
  error: "",
  attempts: 0,
};

function json(payload: unknown): Response {
  return new Response(JSON.stringify(payload), {
    status: 200,
    headers: { "content-type": "application/json" },
  });
}

function stubFetch(items: unknown[]): ReturnType<typeof vi.fn> {
  const mock = vi.fn((url: string) => {
    if (String(url).endsWith("/config")) return Promise.resolve(json({ root: "/root" }));
    return Promise.resolve(json({ items, next_cursor: null, has_more: false }));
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

describe("QualityCheck page", () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    window.history.replaceState({}, "", `/?api=${BASE}`);
    vi.restoreAllMocks();
  });

  it("asks for a project before loading anything", async () => {
    const fetchMock = stubFetch([]);
    const wrapper = mount(QualityCheck);
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(wrapper.text()).toContain("Select a project to view its quality checks.");
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("loads only the active project's tasks", async () => {
    activateProject("p1");
    const fetchMock = stubFetch([SUMMARY]);
    const wrapper = mount(QualityCheck);
    await new Promise((resolve) => setTimeout(resolve, 0));

    const listUrl = String(fetchMock.mock.calls[1]?.[0]);
    expect(listUrl).toContain("project_id=p1");
    expect(wrapper.findAll(".quality-card")).toHaveLength(1);
    expect(wrapper.text()).toContain("demo");
  });

  it("shows the empty state when the project has no task", async () => {
    activateProject("p1");
    stubFetch([]);
    const wrapper = mount(QualityCheck);
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(wrapper.text()).toContain("No tasks match the current filter.");
  });

  it("emits close when leaving the page", async () => {
    activateProject("p1");
    stubFetch([]);
    const wrapper = mount(QualityCheck);
    await new Promise((resolve) => setTimeout(resolve, 0));
    await wrapper.findAll("button")[0].trigger("click");
    expect(wrapper.emitted("close")).toHaveLength(1);
  });
});
