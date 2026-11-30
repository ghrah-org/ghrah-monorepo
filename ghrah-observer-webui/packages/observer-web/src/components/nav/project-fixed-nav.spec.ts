// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

// @vitest-environment happy-dom

import { useProjectsStore } from "@ghrah/observer-core";
import { mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";
import ProjectFixedNav from "./project-fixed-nav.vue";

const ALWAYS_ENABLED_ROWS = 2; // 「自进化」「质量检查」不依赖 Project；其余是 Project 视图

describe("ProjectFixedNav", () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    window.location.hash = "";
  });

  it("disables project views without an active project", () => {
    const wrapper = mount(ProjectFixedNav);
    expect(wrapper.text()).toContain("Select a project to open project views");
    const projectRows = wrapper.findAll("button").slice(ALWAYS_ENABLED_ROWS);
    expect(projectRows).toHaveLength(5);
    expect(projectRows.every((button) => button.attributes("disabled") !== undefined)).toBe(true);
  });

  it("opens the quality page without a project so it can prompt for one", async () => {
    const wrapper = mount(ProjectFixedNav);
    await wrapper.findAll("button")[1].trigger("click");
    expect(window.location.hash).toBe("#/quality");
  });

  it("opens the quality page through the in-app hash route", async () => {
    const projects = useProjectsStore();
    projects.setProjectsFromList([
      { project_id: "p1", name: "Project One", archived_at: null } as never,
    ]);
    projects.setActiveProject("p1");
    const open = vi.spyOn(window, "open").mockImplementation(() => null);
    const wrapper = mount(ProjectFixedNav);
    const rows = wrapper.findAll("button");
    expect(rows[1].text()).toContain("Quality check");

    await rows[1].trigger("click");

    expect(window.location.hash).toBe("#/quality");
    expect(open).not.toHaveBeenCalled();
    open.mockRestore();
  });

  it("opens the evolution page through the in-app hash route", async () => {
    const wrapper = mount(ProjectFixedNav);
    await wrapper.findAll("button")[0].trigger("click");
    expect(window.location.hash).toBe("#/evolution");
  });

  it("emits project-scoped fixed views", async () => {
    const open = vi.spyOn(window, "open").mockImplementation(() => null);
    const projects = useProjectsStore();
    projects.setProjectsFromList([
      { project_id: "p1", name: "Project One", archived_at: null } as never,
    ]);
    projects.setActiveProject("p1");
    const wrapper = mount(ProjectFixedNav);

    for (const button of wrapper.findAll("button")) await button.trigger("click");

    expect(wrapper.emitted("openProjectView")).toEqual([
      [{ kind: "changes", projectId: "p1" }],
      [{ kind: "agents", projectId: "p1" }],
      [{ kind: "assembly", projectId: "p1" }],
      [{ kind: "artifacts", projectId: "p1" }],
      [{ kind: "project", projectId: "p1" }],
    ]);
    open.mockRestore();
  });
});
