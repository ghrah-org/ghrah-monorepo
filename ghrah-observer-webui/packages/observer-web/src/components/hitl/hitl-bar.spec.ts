// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

// @vitest-environment happy-dom

import { useHitlStore } from "@ghrah/observer-core";
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { nextTick } from "vue";

const respond = vi.fn();
vi.mock("@/composables/useObserver", () => ({
  useObserver: () => ({ sendHitlResponse: respond }),
}));

import HitlBar from "./hitl-bar.vue";

function add(id: string, agent: string, session: string, deadline?: string) {
  useHitlStore().onHitlRequest({
    promise_id: id,
    project_id: "p1",
    agent_id: agent,
    agent_name: agent,
    ability_name: "deploy",
    session_id: session,
    deadline_at: deadline ?? null,
    tool_args: { target: id },
    context: {},
    reason: "",
  });
}

describe("HitlBar", () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    respond.mockReset().mockResolvedValue(true);
  });

  it("没有待审批时不渲染", () => {
    const view = mount(HitlBar);
    expect(view.find(".hitl-bar").exists()).toBe(false);
    view.unmount();
  });

  it("默认展示十条请求，摘要按 Agent 汇总，列表按会话分组", async () => {
    for (let index = 0; index < 10; index += 1) {
      add(`p-${index}`, index > 5 ? "coder" : "researcher", index % 2 ? "one" : "two");
    }
    const view = mount(HitlBar);
    try {
      expect(view.get(".hitl-bar").text()).toContain("10 pending approval");
      expect(view.get(".hitl-bar").text()).toContain("researcher ×6");
      expect(view.get(".hitl-bar").text()).toContain("coder ×4");
      expect(view.findAll("#hitl-bar-panel li")).toHaveLength(10);
      expect(view.findAll("#hitl-bar-panel h3")).toHaveLength(4);
      add("late", "coder", "one");
      await nextTick();
      expect(view.get(".hitl-bar").text()).toContain("11 pending approval");
      const newest = view.get("#hitl-request-late");
      expect(newest.classes()).toContain("hitl-request-highlight");
      expect(newest.element.parentElement?.firstElementChild).toBe(newest.element);
    } finally {
      view.unmount();
    }
  });

  it("组批仅批准点击时的待办并显示部分失败", async () => {
    add("one", "coder", "session");
    add("two", "coder", "session");
    add("other", "researcher", "another");
    respond.mockImplementation(async (id: string) => {
      if (id === "one") {
        useHitlStore().removeRequest(id);
        return true;
      }
      return false;
    });
    const view = mount(HitlBar);
    try {
      await view
        .findAll("button")
        .find((button) => button.text() === "Approve all (2)")!
        .trigger("click");
      add("late", "coder", "session");
      await flushPromises();
      expect(respond.mock.calls).toEqual([
        ["two", true],
        ["one", true],
      ]);
      expect(view.text()).toContain("Some approvals could not be sent");
      expect(view.find("#hitl-request-one").exists()).toBe(false);
      expect(view.find("#hitl-request-two").exists()).toBe(true);
      expect(view.find("#hitl-request-late").exists()).toBe(true);
    } finally {
      view.unmount();
    }
  });

  it("只为有截止值的审批渲染倒计时", () => {
    add("no-deadline", "coder", "session");
    add("finite", "coder", "session", new Date(Date.now() + 30_000).toISOString());
    const view = mount(HitlBar);
    try {
      expect(view.get("#hitl-request-finite").text()).toContain("Automatically rejects in");
      expect(view.get("#hitl-request-no-deadline").text()).not.toContain(
        "Automatically rejects in",
      );
    } finally {
      view.unmount();
    }
  });
});
