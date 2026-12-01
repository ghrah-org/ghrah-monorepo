// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

// @vitest-environment happy-dom

import type { QualityCheckReportView } from "@ghrah/protocol";
import { mount } from "@vue/test-utils";
import { describe, expect, it } from "vitest";
import QualityReport from "./quality-report.vue";

function item(patch: Record<string, unknown>) {
  return {
    id: "S1",
    name: "声明与正文一致",
    severity: "high",
    status: "pass",
    detail: "声明一致",
    location: "skills/demo/SKILL.md:1",
    evidence: [],
    criterion: "frontmatter 与成员声明是否一致",
    suggestion: "",
    ...patch,
  };
}

function report(patch: Partial<QualityCheckReportView> = {}): QualityCheckReportView {
  return {
    check_id: "abc12345",
    ability: "fixtures.demo@0.1.0",
    ability_version: "0.1.0",
    target_skill: "demo",
    sha256: "sha256:" + "a".repeat(64),
    skill_sha256: "sha256:" + "b".repeat(64),
    coverage: { skill: "implemented", operation: "reserved" },
    engine: {
      kind: "fake",
      model: "fake",
      prompt_version: "qc-rubric-v3",
      turns: 3,
      tool_calls: 2,
      input_tokens: 0,
      output_tokens: 0,
      duration_ms: 0,
    },
    reproducible: false,
    static: {
      skill: {
        counts: { pass: 5, warn: 0, fail: 1 },
        items: [
          item({}),
          item({
            id: "S2",
            name: "description 三要素",
            status: "fail",
            detail: "description 缺少 when-to-use / when-not-to-use",
            location: "skills/demo/SKILL.md:3",
            evidence: ["description: 定义结构"],
            criterion: "description 是否同时说明 what / when-to-use / when-not-to-use",
            suggestion: "补充何时使用、何时不该使用",
          }),
        ],
        reserved: [{ id: "S5", reason: "本版不实现" }],
      },
      operation: {
        status: "reserved",
        items: [item({ id: "O1", name: "entry 与成员键一致", severity: "info", status: "skip" })],
      },
    },
    unresolved: [],
    verdict: "pass_with_warn",
    admissible_for_evolution: true,
    ...patch,
  } as unknown as QualityCheckReportView;
}

describe("QualityReport", () => {
  it("explains the verdict is advisory and lists counts", () => {
    const wrapper = mount(QualityReport, { props: { report: report() } });
    const text = wrapper.text();

    expect(text).toContain("Pass with suggestions");
    expect(text).toContain("do not block admission");
    expect(text).toContain("5");
  });

  it("shows check point, issue and fix suggestion for non-pass items", () => {
    const wrapper = mount(QualityReport, { props: { report: report() } });
    const failing = wrapper.find(".quality-item.is-fail");

    expect(failing.text()).toContain("description 是否同时说明");
    expect(failing.text()).toContain("description 缺少 when-to-use");
    expect(failing.text()).toContain("补充何时使用、何时不该使用");
    expect(failing.text()).toContain("Suggested fix");
  });

  it("does not show a fix suggestion section for passing items", () => {
    const wrapper = mount(QualityReport, { props: { report: report() } });
    const passing = wrapper.find(".quality-item.is-pass");

    expect(passing.text()).not.toContain("Suggested fix");
  });
});
