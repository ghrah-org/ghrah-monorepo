// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

// @vitest-environment happy-dom

import { useProjectsStore } from "@ghrah/observer-core";
import { mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it } from "vitest";
import ProjectFixedNav from "./project-fixed-nav.vue";

const ALWAYS_ENABLED_ROWS = 2; // 自进化 / 质量检查均为全局入口，无 Project 也可打开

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

  it("opens evolution without a project", async () => {
    const wrapper = mount(ProjectFixedNav);
    await wrapper.findAll("button")[0].trigger("click");
    expect(wrapper.emitted("openProjectView")).toEqual([[{ kind: "evolution", projectId: "" }]]);
  });

  it("opens the quality view without a project so the panel can prompt", async () => {
    const wrapper = mount(ProjectFixedNav);
    await wrapper.findAll("button")[1].trigger("click");
    expect(wrapper.emitted("openProjectView")).toEqual([[{ kind: "quality", projectId: "" }]]);
  });

  it("emits project-scoped fixed views", async () => {
    const projects = useProjectsStore();
    projects.setProjectsFromList([
      { project_id: "p1", name: "Project One", archived_at: null } as never,
    ]);
    projects.setActiveProject("p1");
    const wrapper = mount(ProjectFixedNav);

    for (const button of wrapper.findAll("button")) await button.trigger("click");

    expect(wrapper.emitted("openProjectView")).toEqual([
      [{ kind: "evolution", projectId: "p1" }],
      [{ kind: "quality", projectId: "p1" }],
      [{ kind: "changes", projectId: "p1" }],
      [{ kind: "agents", projectId: "p1" }],
      [{ kind: "assembly", projectId: "p1" }],
      [{ kind: "artifacts", projectId: "p1" }],
      [{ kind: "project", projectId: "p1" }],
    ]);
  });
});
