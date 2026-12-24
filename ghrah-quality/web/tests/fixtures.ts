// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

/** 测试夹具：仅用于断言渲染与状态转移，不进入生产 bundle。 */

import type {
  QualityCheckReportView,
  QualityCheckStatusView,
  QualityCheckSummaryView,
  QualityEndpointOption,
  QualitySkillOption,
} from "../src/types.ts";

export function summary(overrides: Partial<QualityCheckSummaryView> = {}): QualityCheckSummaryView {
  return {
    check_id: "chk-20261224-001",
    state: "running",
    package: "ghrah.ability.quality@1.2.0",
    ability: "ghrah/ability/quality",
    target_skill: "lint",
    project_id: "proj-1",
    verdict: null,
    created_at: "2026-12-24T10:00:00Z",
    finished_at: null,
    error: "",
    attempts: 1,
    ...overrides,
  };
}

export function doneTask(overrides: Partial<QualityCheckSummaryView> = {}): QualityCheckSummaryView {
  return summary({
    check_id: "chk-20261224-done",
    state: "done",
    verdict: "reject",
    finished_at: "2026-12-24T10:05:00Z",
    attempts: 2,
    ...overrides,
  });
}

export function status(overrides: Partial<QualityCheckStatusView> = {}): QualityCheckStatusView {
  return {
    check_id: "chk-20261224-001",
    state: "running",
    progress: { items_total: 6, items_done: 3, current: "核对静态规则" },
    created_at: "2026-12-24T10:00:00Z",
    started_at: "2026-12-24T10:00:05Z",
    finished_at: null,
    owner_pid: 4321,
    attempts: 1,
    engine: { turns: 5, tool_calls: 7, input_tokens: 1200, output_tokens: 340, model: "deepseek-chat" },
    error: null,
    ...overrides,
  };
}

export function report(overrides: Partial<QualityCheckReportView> = {}): QualityCheckReportView {
  return {
    check_id: "chk-20261224-done",
    ability: "ghrah/ability/quality",
    ability_version: "1.2.0",
    target_skill: "lint",
    sha256: "a".repeat(64),
    skill_sha256: "b".repeat(64),
    coverage: { skill: "implemented", operation: "implemented" },
    engine: {
      kind: "quality-check", model: "report-model", prompt_version: "v3", turns: 6, tool_calls: 9,
      input_tokens: 1500, output_tokens: 420, duration_ms: 8200,
    },
    reproducible: false,
    static: {
      skill: {
        counts: { pass: 1, warn: 1, fail: 2 },
        items: [
          {
            id: "q-01", name: "触发条件明确", severity: "high", status: "fail",
            detail: "描述里没有写清触发边界", location: "SKILL.md:12", evidence: ["缺少 when 条件", "与正文矛盾"],
            criterion: "技能必须声明适用输入", suggestion: "补充触发条件与反例",
          },
          {
            id: "q-02", name: "证据可复现", severity: "warn", status: "pass",
            detail: "证据均指向仓库文件", location: "SKILL.md:20", evidence: [], criterion: "", suggestion: "",
          },
        ],
        reserved: [{ id: "q-77", reason: "需要运行时环境" }],
      },
      operation: {
        status: "implemented",
        items: [
          {
            id: "op-01", name: "脚本入口", severity: "info", status: "skip",
            detail: "", location: "scripts/run.sh", evidence: [], criterion: "", suggestion: "",
          },
        ],
      },
    },
    unresolved: ["q-09"],
    verdict: "reject",
    admissible_for_evolution: false,
    rules_version: "2026.12",
    ...overrides,
  };
}

export const endpoints: QualityEndpointOption[] = [
  { id: "ep-1", name: "deepseek-main", modelName: "deepseek-chat", providerName: "deepseek", apiFormat: "openai" },
  { id: "ep-2", name: "glm-main", modelName: "glm-5", providerName: "zhipu", apiFormat: "openai" },
];

export const skills: QualitySkillOption[] = [
  { ability: "ghrah/ability/quality", identity: "ghrah.ability/quality", version: "1.2.0", title: "质量检查", skill: "lint", origin: "workspace:q" },
  { ability: "ghrah/ability/quality", identity: "ghrah.ability/quality", version: "1.2.0", title: "质量检查", skill: "audit", origin: "workspace:q" },
  { ability: "ghrah/ability/ops", identity: "ghrah.ability/ops", version: "0.3.0", title: "运维检查", skill: "restart", origin: "builtin" },
];
