// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

/** 选择器分组/搜索/提交体、运行时配置、文案表与纯模型逻辑。 */

import test from "node:test";
import assert from "node:assert/strict";

import { parseRuntimeConfig, resolveRuntimeConfig } from "../src/config.ts";
import { createTranslator, detectLocale, otherLocale, translate } from "../src/messages.ts";
import { en } from "../src/messages.en.ts";
import { zh } from "../src/messages.zh.ts";
import {
  ABNORMAL_STATES,
  ACTIVE_STATES,
  FILTERS,
  STAGES,
  buildStageNodes,
  canCancelTask,
  canRetryTask,
  canStartTask,
  filterTasks,
  formatTime,
  selectEngineInfo,
  stageCurrentNote,
  stageItemsLabel,
  stateLabel,
  verdictLabel,
} from "../src/model.ts";
import {
  DEFAULT_MAX_TOOL_CALLS,
  DEFAULT_MAX_TURNS,
  buildManualInput,
  buildPickedInput,
  groupSkillsForPicker,
  isPicked,
  missingManualField,
  toggleExpanded,
} from "../src/selectors.ts";
import type {
  QualityCheckState,
  QualityCheckStatusView,
  QualityCheckSummaryView,
  QualityEngineInfoView,
  QualitySkillOption,
} from "../src/types.ts";

const t = createTranslator(() => "zh-CN");

function option(overrides: Partial<QualitySkillOption> = {}): QualitySkillOption {
  return {
    ability: "ghrah/ability/quality",
    identity: "ghrah.ability/quality",
    version: "1.2.0",
    title: "质量检查",
    skill: "lint",
    origin: "workspace:q",
    ...overrides,
  };
}

const options: QualitySkillOption[] = [
  option({ skill: "lint" }),
  option({ skill: "audit" }),
  option({ ability: "other/ability/ops", identity: "other.ability/ops", version: "0.3.0", title: "运维", skill: "restart", origin: "builtin" }),
  option({ ability: "ghrah/ability/quality", version: "2.0.0", skill: "lint", origin: "builtin" }),
];

test("选择器按 ability@version 分组，搜索匹配 ability/title/skill 且忽略大小写", () => {
  const all = groupSkillsForPicker(options, "");
  assert.deepEqual(all.map((group) => [group.key, group.title, group.skills.map((item) => item.skill)]), [
    ["ghrah/ability/quality@1.2.0", "质量检查", ["lint", "audit"]],
    ["other/ability/ops@0.3.0", "运维", ["restart"]],
    ["ghrah/ability/quality@2.0.0", "质量检查", ["lint"]],
  ]);
  assert.deepEqual(groupSkillsForPicker(options, "AUDIT").map((group) => group.key), ["ghrah/ability/quality@1.2.0"]);
  assert.deepEqual(groupSkillsForPicker(options, "运维").map((group) => group.key), ["other/ability/ops@0.3.0"]);
  assert.deepEqual(groupSkillsForPicker(options, "  RESTART ").map((group) => group.key), ["other/ability/ops@0.3.0"]);
  assert.deepEqual(groupSkillsForPicker(options, "no-such-skill"), []);
  // 返回副本，后续展开/勾选不会改写源目录。
  all[0]?.skills.push(option({ skill: "mutated" }));
  assert.equal(options.length, 4);
});

test("展开集合与勾选项判定沿用原交互", () => {
  const first = toggleExpanded(new Set<string>(), "a");
  assert.deepEqual([...first], ["a"]);
  const second = toggleExpanded(first, "b");
  assert.deepEqual([...first], ["a"], "原集合不被修改");
  assert.deepEqual([...second].sort(), ["a", "b"]);
  assert.deepEqual([...toggleExpanded(second, "a")], ["b"]);
  assert.equal(isPicked(null, options[0] as QualitySkillOption), false);
  assert.equal(isPicked(options[0] as QualitySkillOption, option()), true);
  assert.equal(isPicked(options[0] as QualitySkillOption, option({ skill: "audit" })), false);
  assert.equal(isPicked(options[0] as QualitySkillOption, option({ ability: "x" })), false);
  assert.equal(isPicked(options[0] as QualitySkillOption, option({ version: "9.9.9" })), true);
});

test("选择项提交体与默认预算/端点规则", () => {
  assert.equal(DEFAULT_MAX_TURNS, "12");
  assert.equal(DEFAULT_MAX_TOOL_CALLS, "40");
  const picked = buildPickedInput(options[0] as QualitySkillOption, {
    modelEndpoint: "", maxTurns: "12", maxToolCalls: "40", autoStart: true,
  });
  assert.deepEqual(picked, {
    ability: "ghrah.ability/quality",
    ability_version: "1.2.0",
    skill: "lint",
    model_endpoint: null,
    max_turns: 12,
    max_tool_calls: 40,
    auto_start: true,
  });
  const withEndpoint = buildPickedInput(options[2] as QualitySkillOption, {
    modelEndpoint: "endpoint-1", maxTurns: "0", maxToolCalls: "abc", autoStart: false,
  });
  assert.equal(withEndpoint.ability, "other.ability/ops");
  assert.equal(withEndpoint.model_endpoint, "endpoint-1");
  assert.equal(withEndpoint.max_turns, null, "origin：非法/空预算转 null");
  assert.equal(withEndpoint.max_tool_calls, null);
  assert.equal(withEndpoint.auto_start, false);
});

test("独立部署手工 fallback：提交体与必填校验", () => {
  const base = { ability: " ghrah/ability/manual ", abilityVersion: " 1.0.0 ", skill: " check ", modelEndpoint: " ep-manual " };
  assert.deepEqual(buildManualInput(base, {
    modelEndpoint: "endpoint-1", maxTurns: "12", maxToolCalls: "40", autoStart: true,
  }), {
    ability: "ghrah/ability/manual",
    ability_version: "1.0.0",
    skill: "check",
    model_endpoint: "ep-manual",
    max_turns: 12,
    max_tool_calls: 40,
    auto_start: true,
  });
  const fallbackEndpoint = buildManualInput({ ...base, modelEndpoint: "  " }, {
    modelEndpoint: "", maxTurns: "", maxToolCalls: "", autoStart: false,
  });
  assert.equal(fallbackEndpoint.model_endpoint, null);
  assert.equal(fallbackEndpoint.max_turns, null);
  assert.equal(fallbackEndpoint.max_tool_calls, null);
  assert.equal(missingManualField(base), null);
  assert.equal(missingManualField({ ability: " ", abilityVersion: "1", skill: "s", modelEndpoint: "" }), "ability");
  assert.equal(missingManualField({ ability: "a", abilityVersion: "", skill: "s", modelEndpoint: "" }), "abilityVersion");
  assert.equal(missingManualField({ ability: "a", abilityVersion: "1", skill: "  ", modelEndpoint: "" }), "skill");
});

test("运行时配置：global < prop < query，忽略类型不符的字段且不伪造目录", () => {
  const globalConfig = {
    apiBaseUrl: "http://global:1/",
    apiToken: "global-token",
    endpoints: [{ id: "g", name: "global-endpoint" }],
    skills: { groups: [{ full_name: "g/ability/x", skills: ["s"] }] },
    catalogUrl: "http://global/catalog.json",
    locale: "en-US",
  };
  const fromGlobal = resolveRuntimeConfig(undefined, "", globalConfig);
  assert.equal(fromGlobal.apiBaseUrl, "http://global:1/");
  assert.equal(fromGlobal.apiToken, "global-token");
  assert.equal(fromGlobal.catalogUrl, "http://global/catalog.json");
  assert.equal(fromGlobal.locale, "en-US");
  assert.equal(fromGlobal.endpoints?.length, 1);

  const fromProp = resolveRuntimeConfig({
    baseUrl: "http://prop:2", token: "prop-token", locale: "zh-CN", endpoints: [{ name: "prop-endpoint" }],
  }, "", globalConfig);
  assert.equal(fromProp.apiBaseUrl, "http://prop:2");
  assert.equal(fromProp.apiToken, "prop-token");
  assert.equal(fromProp.locale, "zh-CN");
  assert.deepEqual(fromProp.endpoints?.map((item) => item.name), ["prop-endpoint"]);
  assert.equal(fromProp.skills && "groups" in fromProp.skills ? fromProp.skills.groups?.length : 0, 1, "prop 未覆盖时保留 global skills");

  const fromQuery = resolveRuntimeConfig({ apiBaseUrl: "http://prop:2" }, "?quality-api=http%3A%2F%2Fquery%3A3&quality-catalog=%2Fcat.json&quality-locale=en-US", globalConfig);
  assert.equal(fromQuery.apiBaseUrl, "http://query:3");
  assert.equal(fromQuery.catalogUrl, "/cat.json");
  assert.equal(fromQuery.locale, "en-US");
  assert.equal(fromQuery.apiToken, "global-token");
  assert.equal(resolveRuntimeConfig(undefined, "?api=http://legacy:4", {}).apiBaseUrl, "http://legacy:4");
});

test("运行时配置解析丢弃垃圾输入，不把任意对象当目录", () => {
  assert.deepEqual(parseRuntimeConfig(null), {});
  assert.deepEqual(parseRuntimeConfig("not-an-object"), {});
  assert.deepEqual(parseRuntimeConfig({ apiBaseUrl: 42, endpoints: "bad", skills: { groups: "bad" }, locale: "fr-FR" }), {});
  const parsed = parseRuntimeConfig({ skills: [{ full_name: "a/b", skills: ["s"] }], locale: "zh-CN" });
  assert.equal(Array.isArray(parsed.skills), true);
  assert.equal(parsed.locale, "zh-CN");
  assert.equal(parseRuntimeConfig({ skills: { groups: [] } }).skills && "groups" in parseRuntimeConfig({ skills: { groups: [] } }).skills! ? true : false, true);
});

function flattenKeys(value: unknown, prefix: string): string[] {
  if (value === null || typeof value !== "object") return [prefix];
  return Object.entries(value as Record<string, unknown>).flatMap(([key, child]) =>
    flattenKeys(child, prefix ? `${prefix}.${key}` : key),
  );
}

test("中英文消息表节点完全对齐，默认中文、英文可切换并支持插值", () => {
  const zhKeys = flattenKeys(zh, "").sort();
  const enKeys = flattenKeys(en, "").sort();
  assert.ok(zhKeys.length > 100, "应包含原 quality/common 消息表");
  assert.deepEqual(enKeys, zhKeys);
  assert.equal(translate("zh-CN", "quality.title"), "Skill 质量检查");
  assert.equal(translate("en-US", "quality.title"), "Skill quality check");
  assert.equal(translate("zh-CN", "quality.flash.created", { id: "chk-1", state: "待启动" }), "已创建任务 chk-1（待启动）");
  assert.equal(translate("zh-CN", "quality.flash.started", { id: "chk-2" }), "已启动任务 chk-2，等待状态轮询");
  assert.equal(translate("en-US", "quality.flash.started", { id: "chk-2" }), "Task chk-2 started; polling for status");
  assert.equal(translate("zh-CN", "quality.flash.cancelled", { id: "chk-3" }), "已结束任务 chk-3");
  assert.equal(translate("zh-CN", "no.such.key"), "no.such.key");
  assert.equal(translate("zh-CN", "quality.flash.created", { id: "chk-1" }), "已创建任务 chk-1（{state}）", "缺失参数保留占位符");
  assert.equal(detectLocale("en"), "en-US");
  assert.equal(detectLocale("zh-TW"), "zh-CN");
  assert.equal(detectLocale(undefined), "zh-CN");
  assert.equal(otherLocale("zh-CN"), "en-US");
  assert.equal(otherLocale("en-US"), "zh-CN");
  const english = createTranslator(() => "en-US");
  assert.equal(english("quality.create"), "New task");
});

const tasks: QualityCheckSummaryView[] = [
  { check_id: "c-pending", state: "pending", package: "p", ability: "a", target_skill: "s", project_id: "p1", verdict: null, created_at: "2026-12-24T10:00:00Z", finished_at: null, error: "", attempts: 0 },
  { check_id: "c-queued", state: "queued", package: "p", ability: "a", target_skill: "s", project_id: "p1", verdict: null, created_at: "2026-12-24T10:01:00Z", finished_at: null, error: "", attempts: 0 },
  { check_id: "c-running", state: "running", package: "p", ability: "a", target_skill: "s", project_id: "p1", verdict: null, created_at: "2026-12-24T10:02:00Z", finished_at: null, error: "", attempts: 0 },
  { check_id: "c-done", state: "done", package: "p", ability: "a", target_skill: "s", project_id: "p1", verdict: "pass", created_at: "2026-12-24T10:03:00Z", finished_at: "2026-12-24T10:04:00Z", error: "", attempts: 1 },
  { check_id: "c-failed", state: "failed", package: "p", ability: "a", target_skill: "s", project_id: "p1", verdict: null, created_at: "2026-12-24T10:05:00Z", finished_at: "2026-12-24T10:06:00Z", error: "engine_error", attempts: 1 },
  { check_id: "c-cancelled", state: "cancelled", package: "p", ability: "a", target_skill: "s", project_id: "p1", verdict: null, created_at: "2026-12-24T10:07:00Z", finished_at: null, error: "", attempts: 1 },
  { check_id: "c-interrupted", state: "interrupted", package: "p", ability: "a", target_skill: "s", project_id: "p1", verdict: null, created_at: "2026-12-24T10:08:00Z", finished_at: null, error: "", attempts: 1 },
  { check_id: "c-stale", state: "stale", package: "p", ability: "a", target_skill: "s", project_id: "p1", verdict: null, created_at: "2026-12-24T10:09:00Z", finished_at: null, error: "", attempts: 1 },
  { check_id: "c-invalid", state: "invalid", package: "p", ability: "a", target_skill: "s", project_id: "p1", verdict: null, created_at: "2026-12-24T10:10:00Z", finished_at: null, error: "", attempts: 1 },
];
const byId = (id: string): QualityCheckSummaryView => {
  const found = tasks.find((task) => task.check_id === id);
  if (!found) throw new Error(`missing fixture ${id}`);
  return found;
};

test("任务过滤：all/pending/active/done/abnormal 与原筛选一致", () => {
  assert.deepEqual([...FILTERS], ["all", "pending", "active", "done", "abnormal"]);
  assert.deepEqual([...ACTIVE_STATES].sort(), ["queued", "running"]);
  assert.deepEqual([...ABNORMAL_STATES].sort(), ["cancelled", "failed", "interrupted", "stale"]);
  assert.equal(filterTasks(tasks, "all").length, tasks.length);
  assert.deepEqual(filterTasks(tasks, "pending").map((task) => task.state), ["pending"]);
  assert.deepEqual(filterTasks(tasks, "active").map((task) => task.state), ["queued", "running"]);
  assert.deepEqual(filterTasks(tasks, "done").map((task) => task.state), ["done"]);
  assert.deepEqual(filterTasks(tasks, "abnormal").map((task) => task.state), ["failed", "cancelled", "interrupted", "stale"]);
  assert.equal(filterTasks(tasks, "all")[0] === tasks[0], true);
});

test("启动/重试/取消/结束操作仅按 origin 状态开放", () => {
  const expectedStart = ["pending", "interrupted"];
  const expectedRetry = ["failed"];
  const expectedCancel = ["pending", "queued", "running"];
  for (const task of tasks) {
    assert.equal(canStartTask(task), expectedStart.includes(task.state), `start ${task.state}`);
    assert.equal(canRetryTask(task), expectedRetry.includes(task.state), `retry ${task.state}`);
    assert.equal(canCancelTask(task), expectedCancel.includes(task.state), `cancel ${task.state}`);
  }
  assert.equal(canStartTask(null), false);
  assert.equal(canRetryTask(null), false);
  assert.equal(canCancelTask(null), false);
});

function status(overrides: Partial<QualityCheckStatusView> = {}): QualityCheckStatusView {
  return {
    check_id: "c-running",
    state: "running",
    progress: { items_total: 6, items_done: 2, current: "verify" },
    created_at: "2026-12-24T10:02:00Z",
    started_at: "2026-12-24T10:02:10Z",
    finished_at: null,
    owner_pid: 1234,
    attempts: 1,
    engine: { turns: 3, tool_calls: 5, input_tokens: 100, output_tokens: 50, model: "deepseek" },
    error: null,
    ...overrides,
  };
}

test("引擎信息优先带 model 的 status.engine，否则回退 report.engine", () => {
  const reportEngine: QualityEngineInfoView = {
    kind: "quality", model: "report-model", prompt_version: "v1", turns: 4, tool_calls: 6,
    input_tokens: 10, output_tokens: 20, duration_ms: 900,
  };
  const report = { check_id: "c-done", engine: reportEngine } as never;
  assert.equal(selectEngineInfo(status(), report)?.model, "deepseek");
  assert.equal(selectEngineInfo(status({ engine: { turns: 0, tool_calls: 0, input_tokens: 0, output_tokens: 0, model: "" } }), report)?.model, "report-model");
  assert.equal(selectEngineInfo(undefined, undefined), null);
  assert.equal(selectEngineInfo(undefined, report)?.model, "report-model");
});

test("六阶段 stepper：pending/queued/running/done/rejected/failed/interrupted/stale", () => {
  assert.deepEqual([...STAGES], ["create", "facts", "agent", "verify", "persist", "verdict"]);
  const snapshot = (task: QualityCheckSummaryView, next?: QualityCheckStatusView) =>
    buildStageNodes(task, next, t).map((node) => `${node.key}:${node.order}:${node.state}:${node.glyph}:${node.note}`);

  const pending = buildStageNodes(byId("c-pending"), undefined, t);
  assert.deepEqual(pending.map((node) => node.state), ["done", "done", "waiting", "idle", "idle", "idle"]);
  assert.equal(pending[2]?.note, "待启动");
  assert.equal(pending[0]?.glyph, "✓");

  const queued = buildStageNodes(byId("c-queued"), status({ state: "queued" }), t);
  assert.deepEqual(queued.map((node) => node.state), ["done", "done", "active", "idle", "idle", "idle"]);

  const running = buildStageNodes(byId("c-running"), status({ progress: { items_total: 6, items_done: 2, current: "verify" } }), t);
  assert.deepEqual(running.map((node) => node.state), ["done", "done", "active", "idle", "idle", "idle"]);
  assert.equal(running[2]?.note, "2/6");
  assert.equal(stageCurrentNote(byId("c-running"), status(), t), "verify");
  assert.equal(stageItemsLabel(byId("c-running"), status()), "2/6");

  const done = snapshot(byId("c-done"), undefined);
  assert.deepEqual(done.map((line) => line.split(":")[2]), ["done", "done", "done", "done", "done", "done"]);
  assert.match(done[5] ?? "", /^verdict:6:done:✓:通过$/);
  assert.equal(stageCurrentNote(byId("c-done"), undefined, t), "已完成");
  assert.equal(stageItemsLabel(byId("c-done"), undefined), "6/6");

  const rejected = buildStageNodes(byId("c-done"), status({ state: "done", error: { code: "rejected", detail: "需修复" } }), t);
  assert.equal(rejected[5]?.state, "failed");
  assert.equal(rejected[5]?.glyph, "✕");
  assert.equal(rejected[5]?.note, "通过", "verdict 字段优先于 error.code 的标签选择");

  const rejectedTask = buildStageNodes({ ...byId("c-done"), verdict: "reject" }, undefined, t);
  assert.equal(rejectedTask[5]?.state, "failed");
  assert.equal(rejectedTask[5]?.note, "需修复");

  const failed = buildStageNodes(byId("c-failed"), status({ state: "failed", error: { code: "engine_error", detail: "模型端点不可达" } }), t);
  assert.deepEqual(failed.map((node) => node.state), ["done", "done", "failed", "idle", "idle", "idle"]);
  assert.equal(failed[2]?.glyph, "✕");
  assert.equal(failed[2]?.note, "engine_error");
  assert.equal(stageCurrentNote(byId("c-failed"), status({ state: "failed", error: { code: "engine_error", detail: "模型端点不可达" } }), t), "模型端点不可达");

  const interrupted = buildStageNodes(byId("c-interrupted"), undefined, t);
  assert.equal(interrupted[2]?.state, "interrupted");
  assert.equal(interrupted[2]?.glyph, "!");
  assert.equal(interrupted[2]?.note, "已中断");

  const stale = buildStageNodes(byId("c-stale"), undefined, t);
  assert.equal(stale[2]?.state, "idle");
  assert.equal(stale[2]?.note, "心跳过期");
});

test("状态/结论文案与时间格式", () => {
  const states: QualityCheckState[] = ["pending", "queued", "running", "done", "failed", "cancelled", "interrupted", "stale", "invalid"];
  assert.deepEqual(states.map((state) => stateLabel(t, state)), ["待启动", "排队中", "执行中", "已完成", "失败", "已停止", "已中断", "过期", "无效"]);
  assert.equal(verdictLabel(t, "pass"), "通过");
  assert.equal(verdictLabel(t, "pass_with_warn"), "通过（含建议）");
  assert.equal(verdictLabel(t, "reject"), "需修复");
  assert.equal(verdictLabel(t, null), "");
  assert.equal(formatTime(null), "—");
  assert.equal(formatTime("not-a-date"), "—");
  assert.notEqual(formatTime("2026-12-24T10:00:00Z"), "—");
});
