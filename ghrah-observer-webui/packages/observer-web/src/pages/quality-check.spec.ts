// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

// @vitest-environment happy-dom

import { mount } from "@vue/test-utils";
import { beforeEach, describe, expect, it, vi } from "vitest";
import QualityCheck from "./quality-check.vue";

const BASE = "http://quality.test";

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

function json(payload: unknown): Response {
  return new Response(JSON.stringify(payload), {
    status: 200,
    headers: { "content-type": "application/json" },
  });
}

function stubFetch(items: unknown[]): void {
  vi.stubGlobal(
    "fetch",
    vi.fn((url: string) => {
      if (String(url).endsWith("/config")) return Promise.resolve(json({ root: "/root" }));
      return Promise.resolve(json({ items, next_cursor: null, has_more: false }));
    }),
  );
}

describe("QualityCheck page", () => {
  beforeEach(() => {
    window.history.replaceState({}, "", `/?api=${BASE}`);
    vi.restoreAllMocks();
  });

  it("renders the empty state when no task exists", async () => {
    stubFetch([]);
    const wrapper = mount(QualityCheck);
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(wrapper.text()).toContain("No tasks match the current filter.");
  });

  it("renders a task card and its pending stage", async () => {
    stubFetch([SUMMARY]);
    const wrapper = mount(QualityCheck);
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(wrapper.text()).toContain("demo");
    expect(wrapper.findAll(".quality-card")).toHaveLength(1);
    expect(wrapper.text()).toContain("Pending");
  });

  it("emits close when leaving the page", async () => {
    stubFetch([]);
    const wrapper = mount(QualityCheck);
    await new Promise((resolve) => setTimeout(resolve, 0));
    const back = wrapper.findAll("button")[0];
    await back.trigger("click");
    expect(wrapper.emitted("close")).toHaveLength(1);
  });
});
