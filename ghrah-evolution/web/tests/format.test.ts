// 展示辅助单测：锁定原页的持续时间、字节、证据文本、状态类与导出命名。
import test from "node:test";
import assert from "node:assert/strict";

import {
  ACTIVE_STATUSES,
  SIDEBAR_FILTERS,
  connectionOrigin,
  decisionClass,
  errorMessage,
  errorString,
  evidenceOr,
  evidenceText,
  fmtBytes,
  fmtDuration,
  fmtTime,
  hasEvidence,
  labelBadge,
  reportJson,
  shortDateTime,
  shortHash,
  shortTime,
  statusClass,
  statusColor,
  statusLabel,
  taskExportName,
  taskMatches,
  trajectoryMatches,
} from "../src/format.ts";
import { createTranslator } from "../src/messages.ts";

const zh = createTranslator("zh-CN");
const en = createTranslator("en");

test("活动状态集合与侧栏筛选顺序保持原页", () => {
  assert.deepEqual([...ACTIVE_STATUSES].sort(), [
    "aggregating",
    "analyzing",
    "evaluating",
    "ingesting",
    "queued",
    "running",
  ]);
  assert.deepEqual(SIDEBAR_FILTERS, ["all", "running", "rejected", "done"]);
});

test("statusColor 覆盖全部状态且未知状态回退 created", () => {
  assert.deepEqual(
    ["created", "queued", "ingesting", "analyzing", "running", "aggregating", "evaluating", "rejected", "failed", "done"].map(
      statusColor,
    ),
    ["created", "running", "ingesting", "analyzing", "running", "running", "running", "rejected", "failed", "done"],
  );
  assert.equal(statusColor("something-new"), "created");
});

test("statusLabel 走 i18n，中英文键路径一致", () => {
  assert.equal(statusLabel("done", zh), "已完成");
  assert.notEqual(statusLabel("done", en), "已完成");
  assert.match(statusLabel("running", en), /run/i);
  assert.equal(statusLabel("custom-status", zh), "evolution.status.custom-status");
});

test("taskMatches：状态筛选与 id/ability 搜索同时生效", () => {
  const done = { task_id: "evo-20261224-001", status: "done", ability: { full_name: "ghrah/ability/deploy-guard" } };
  const running = { task_id: "evo-20261224-002", status: "aggregating", ability: { full_name: "ghrah/ability/rollback" } };
  const rejected = { task_id: "evo-20261224-003", status: "rejected" };
  const tasks = [done, running, rejected];

  assert.deepEqual(tasks.filter((task) => taskMatches(task, "all", "")), tasks);
  assert.deepEqual(tasks.filter((task) => taskMatches(task, "running", "")), [running]);
  assert.deepEqual(tasks.filter((task) => taskMatches(task, "rejected", "")), [rejected]);
  assert.deepEqual(tasks.filter((task) => taskMatches(task, "done", "")), [done]);
  assert.deepEqual(tasks.filter((task) => taskMatches(task, "all", "  DEPLOY ")), [done]);
  assert.deepEqual(tasks.filter((task) => taskMatches(task, "all", "002")), [running]);
  assert.deepEqual(tasks.filter((task) => taskMatches(task, "done", "rollback")), []);
  // 搜索不匹配 ability 名缺失的任务。
  assert.deepEqual(tasks.filter((task) => taskMatches(task, "rejected", "ability")), []);
});

test("trajectoryMatches：覆盖标题、项目名、项目 id 与全部 ability 名", () => {
  const item = {
    title: "部署超时排查",
    project_name: "客户",
    project_id: "proj-alpha-11111111",
    ability_names: ["deploy-guard", "retry"],
  };
  assert.equal(trajectoryMatches(item, ""), true);
  assert.equal(trajectoryMatches(item, "   "), true);
  assert.equal(trajectoryMatches(item, "部署"), true);
  assert.equal(trajectoryMatches(item, "ALPHA"), true);
  assert.equal(trajectoryMatches(item, "客户"), true);
  assert.equal(trajectoryMatches(item, "retry"), true);
  assert.equal(trajectoryMatches(item, "rollback"), false);
  assert.equal(trajectoryMatches({ title: null, ability_names: null }, "x"), false);
});

test("fmtDuration：null→—，毫秒/秒/分秒三档并四舍五入", () => {
  assert.equal(fmtDuration(null), "—");
  assert.equal(fmtDuration(undefined), "—");
  assert.equal(fmtDuration(0), "0ms");
  assert.equal(fmtDuration(999), "999ms");
  // 先四舍五入再分档：999.4→999ms，999.6→1000→1s。
  assert.equal(fmtDuration(999.4), "999ms");
  assert.equal(fmtDuration(999.6), "1s");
  assert.equal(fmtDuration(1000), "1s");
  assert.equal(fmtDuration(59_999), "59s");
  assert.equal(fmtDuration(60_000), "1m 0s");
  assert.equal(fmtDuration(199_000), "3m 19s");
  assert.equal(fmtDuration(3_600_000), "60m 0s");
  assert.equal(fmtDuration(-5), "0ms");
});

test("fmtBytes：B 整数、KB 一位、MB 两位，空值→—", () => {
  assert.equal(fmtBytes(null), "—");
  assert.equal(fmtBytes(undefined), "—");
  assert.equal(fmtBytes(0), "0 B");
  assert.equal(fmtBytes(1023), "1023 B");
  assert.equal(fmtBytes(1024), "1.0 KB");
  assert.equal(fmtBytes(24_576), "24.0 KB");
  assert.equal(fmtBytes(1024 * 1024 - 1), "1024.0 KB");
  assert.equal(fmtBytes(1024 * 1024), "1.00 MB");
  assert.equal(fmtBytes(1_572_864), "1.50 MB");
});

test("shortHash 与 labelBadge", () => {
  assert.equal(shortHash(""), "—");
  assert.equal(shortHash(null), "—");
  assert.equal(shortHash("abc"), "abc");
  assert.equal(shortHash("123456789012345678"), "123456789012345678");
  assert.equal(shortHash("1234567890123456789"), "123456789012345678…");
  assert.equal(labelBadge("pass"), "done");
  assert.equal(labelBadge("fail"), "danger");
  assert.equal(labelBadge("unknown"), "warn");
  assert.equal(labelBadge(null), "warn");
});

test("statusClass 与 decisionClass", () => {
  assert.equal(statusClass("failed"), "danger");
  assert.equal(statusClass("rejected"), "danger");
  for (const status of ["queued", "ingesting", "analyzing", "running", "aggregating", "evaluating"]) {
    assert.equal(statusClass(status), "active", status);
  }
  assert.equal(statusClass("done"), "done");
  assert.equal(statusClass("created"), "");
  assert.equal(decisionClass("adopt"), "done");
  assert.equal(decisionClass("reject"), "danger");
  assert.equal(decisionClass("manual_review"), "warn");
  assert.equal(decisionClass(null), "warn");
});

test("evidenceText：字符串 trim、对象 title/content/turns、空正文退回 JSON", () => {
  assert.equal(evidenceText(null), "—");
  assert.equal(evidenceText(undefined), "—");
  assert.equal(evidenceText("  hi  "), "hi");
  assert.equal(evidenceText("   "), "—");
  assert.equal(evidenceText([]), "—");
  assert.equal(evidenceText(["a", " b ", "", null]), "a;  b ; null");
  assert.equal(
    evidenceText([{ title: "根因", content: "超时配置缺失", evidence_turns: [3, 7] }]),
    "根因: 超时配置缺失 (turns 3,7)",
  );
  assert.equal(evidenceText([{ title: "", content: "只有内容", evidence_turns: [] }]), "只有内容");
  assert.equal(evidenceText([{ title: "只有标题" }]), "只有标题");
  assert.equal(evidenceText([42, true]), "42; true");
  // 空正文对象回退 JSON.stringify。
  assert.equal(evidenceText([{ title: "", content: "", evidence_turns: [] }]), '{"title":"","content":"","evidence_turns":[]}');
  // 单个非数组对象直接 JSON.stringify（不抽取 title/content）。
  assert.equal(evidenceText({ title: "a", content: "b" }), '{"title":"a","content":"b"}');
  assert.equal(evidenceText(0), "0");
  assert.equal(evidenceText(false), "false");
});

test("hasEvidence / evidenceOr", () => {
  assert.equal(hasEvidence(null), false);
  assert.equal(hasEvidence(" "), false);
  assert.equal(hasEvidence([]), false);
  assert.equal(hasEvidence([{ title: "", content: "" }]), true);
  assert.equal(hasEvidence({}), true);
  assert.deepEqual(evidenceOr([], ["fallback"]), ["fallback"]);
  assert.deepEqual(evidenceOr("not-array", ["fallback"]), ["fallback"]);
  assert.deepEqual(evidenceOr([1], ["fallback"]), [1]);
});

test("错误与导出辅助保持原页字符串化分支", () => {
  assert.equal(errorMessage(new Error("boom")), "boom");
  assert.equal(errorMessage("plain"), "plain");
  assert.equal(errorMessage({ code: 1 }), "[object Object]");
  assert.equal(errorString(null), "null");
  assert.equal(errorString(new Error("x")), "Error: x");
  assert.equal(reportJson(null), "{}");
  assert.equal(reportJson(undefined), "{}");
  assert.equal(reportJson({ a: 1, b: [true] }), '{\n  "a": 1,\n  "b": [\n    true\n  ]\n}');
  assert.equal(taskExportName("evo-20261224-001"), "evo-20261224-001-report.json");
});

test("connectionOrigin 从宿主订阅地址推导只展示的 origin", () => {
  assert.equal(connectionOrigin("http://127.0.0.1:63852/observer/events"), "http://127.0.0.1:63852");
  assert.equal(connectionOrigin("https://host.example:8443/base/events"), "https://host.example:8443");
  assert.equal(connectionOrigin("/observer/events", "http://localhost:4321/"), "http://localhost:4321");
  assert.equal(connectionOrigin(""), "");
  assert.equal(connectionOrigin("http://[bad"), "http://[bad");
});

test("时间格式：空值→—、非法日期原样返回、合法日期输出时分", () => {
  assert.equal(shortTime(null), "—");
  assert.equal(shortDateTime(""), "—");
  assert.equal(fmtTime(undefined), "—");
  assert.equal(shortTime("not-a-date"), "not-a-date");
  assert.equal(shortDateTime("2026-13-40"), "2026-13-40");
  const iso = "2026-12-24T10:00:00+08:00";
  assert.match(shortTime(iso, "en-GB"), /^\d{2}:\d{2}$/);
  assert.match(shortDateTime(iso, "en-GB"), /^\d{2}\/\d{2},? \d{2}:\d{2}$/);
  assert.match(fmtTime(iso, "en-GB"), /^\d{2}\/\d{2},? \d{2}:\d{2}$/);
  // 三种时间展示在小数秒上与原页一样以本地时区为准，不抛异常。
  assert.equal(typeof shortTime(iso), "string");
});
