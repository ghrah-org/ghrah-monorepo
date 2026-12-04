// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

// @vitest-environment happy-dom

import type { QualityCheckStatusView, QualityCheckSummaryView } from "@ghrah/protocol";
import { mount } from "@vue/test-utils";
import { describe, expect, it } from "vitest";
import QualityStageStepper from "./quality-stage-stepper.vue";

function task(patch: Partial<QualityCheckSummaryView>): QualityCheckSummaryView {
  return {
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
    ...patch,
  } as QualityCheckSummaryView;
}

function status(patch: Partial<QualityCheckStatusView> = {}): QualityCheckStatusView {
  return {
    check_id: "abc12345",
    state: "running",
    progress: { items_total: 6, items_done: 3, current: "turn 3" },
    created_at: "2026-01-01T00:00:00Z",
    started_at: "2026-01-01T00:00:01Z",
    finished_at: null,
    owner_pid: 1,
    attempts: 0,
    engine: { turns: 3, tool_calls: 4, input_tokens: 0, output_tokens: 0, model: "fake" },
    error: null,
    ...patch,
  } as QualityCheckStatusView;
}

describe("QualityStageStepper", () => {
  it("marks the create and snapshot stages done and waits for start", () => {
    const wrapper = mount(QualityStageStepper, { props: { task: task({ state: "pending" }) } });
    expect(wrapper.findAll(".quality-step.is-done")).toHaveLength(2);
    expect(wrapper.findAll(".quality-step.is-waiting")).toHaveLength(1);
  });

  it("shows item progress on the active stage while running", () => {
    const wrapper = mount(QualityStageStepper, {
      props: { task: task({ state: "running" }), status: status() },
    });
    expect(wrapper.findAll(".quality-step.is-active")).toHaveLength(1);
    expect(wrapper.text()).toContain("3/6");
  });

  it("finishes every stage for a passing report", () => {
    const wrapper = mount(QualityStageStepper, {
      props: { task: task({ state: "done", verdict: "pass" }) },
    });
    expect(wrapper.findAll(".quality-step.is-done")).toHaveLength(6);
  });

  it("marks the failing stage red", () => {
    const wrapper = mount(QualityStageStepper, {
      props: {
        task: task({ state: "failed" }),
        status: status({ state: "failed", error: { code: "budget_exceeded", detail: "over" } }),
      },
    });
    expect(wrapper.findAll(".quality-step.is-failed")).toHaveLength(1);
    expect(wrapper.text()).toContain("budget_exceeded");
  });
});
