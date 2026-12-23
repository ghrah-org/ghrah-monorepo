import assert from "node:assert/strict";
import test from "node:test";
import {
  advisorLabel,
  advisorTone,
  formatBytes,
  formatDuration,
  formatListTime,
  isActiveStatus,
  parseQualityHash,
  policyModeLabel,
  qualityHash,
  severityLabel,
  shortToken,
  stageLabel,
  statusLabel,
  statusTone,
  subjectKindLabel,
  validityLabel,
  verdictLabel,
  verdictTone,
} from "../src/format.ts";

test("模块内 hash 往返并保留对象、摘要与策略", () => {
  const screen = {
    name: "new" as const,
    prefill: { kind: "ability_version", id: "candidate/a b", digest: "sha256:" + "a".repeat(64), policyId: "structure.v1" },
  };
  const hash = qualityHash(screen);
  assert.equal(hash.startsWith("#/quality/new?"), true);
  assert.deepEqual(parseQualityHash(hash), screen);
  assert.deepEqual(parseQualityHash("#/quality/detail/a%20b"), { name: "detail", id: "a b" });
});

test("未知或损坏的 hash 安全回列表且不抛异常", () => {
  assert.deepEqual(parseQualityHash("#/other/detail/x"), { name: "list" });
  assert.deepEqual(parseQualityHash("#/quality/detail/%E0%A4%A"), { name: "list" });
  assert.deepEqual(parseQualityHash("#/quality/detail/"), { name: "list" });
  assert.deepEqual(parseQualityHash("#/quality/new"), { name: "new" });
  assert.deepEqual(parseQualityHash("#/quality/what"), { name: "list" });
  assert.equal(qualityHash({ name: "list" }), "#/quality");
});

test("三态标签正确且未知结论永不映射为通过", () => {
  assert.equal(verdictLabel("pass"), "通过");
  assert.equal(verdictLabel("reject"), "拒绝");
  assert.equal(verdictLabel("inconclusive"), "无结论");
  assert.equal(verdictLabel(null), "未出结论");
  assert.equal(verdictLabel("future_value"), "future_value");
  assert.equal(verdictTone("pass"), "success");
  assert.equal(verdictTone("reject"), "danger");
  assert.equal(verdictTone("inconclusive"), "warning");
  assert.equal(verdictTone("future_value"), "neutral");
  assert.equal(verdictTone(null), "neutral");
});

test("状态、顾问、严重度等展示保留未知值并给出中性色调", () => {
  assert.equal(statusLabel("queued"), "排队中");
  assert.equal(statusLabel("running"), "检查中");
  assert.equal(statusLabel("succeeded"), "已完成");
  assert.equal(statusLabel("failed"), "失败");
  assert.equal(statusLabel("cancelled"), "已取消");
  assert.equal(statusLabel("new_status"), "new_status");
  assert.equal(statusTone("succeeded"), "success");
  assert.equal(statusTone("failed"), "danger");
  assert.equal(statusTone("running"), "info");
  assert.equal(statusTone("new_status"), "neutral");
  assert.equal(advisorLabel("not_run_due_to_reject"), "未调用");
  assert.equal(advisorLabel("not_required"), "未启用");
  assert.equal(advisorLabel("reviewing"), "reviewing");
  assert.equal(advisorTone("failed"), "danger");
  assert.equal(advisorTone("reviewing"), "neutral");
  assert.equal(severityLabel("warn"), "警告");
  assert.equal(severityLabel("high"), "高严重度");
  assert.equal(stageLabel("fetching"), "读取不可变快照");
  assert.equal(stageLabel("mystery"), "mystery");
  assert.equal(validityLabel("expired"), "已过期");
  assert.equal(validityLabel(null), "未签发");
  assert.equal(subjectKindLabel("ability_candidate"), "暂存候选");
  assert.equal(subjectKindLabel("ability_version"), "已发布版本");
  assert.equal(policyModeLabel("disabled"), "确定性");
  assert.equal(policyModeLabel("required"), "需文本顾问");
  assert.equal(isActiveStatus("queued"), true);
  assert.equal(isActiveStatus("running"), true);
  assert.equal(isActiveStatus("succeeded"), false);
});

test("日期、摘要与单位格式化在边界输入下稳定", () => {
  const now = new Date(2026, 11, 22, 15, 30, 0).getTime();
  assert.equal(formatListTime(new Date(2026, 11, 22, 9, 5).toISOString(), now), "今天 09:05");
  assert.equal(formatListTime(new Date(2026, 11, 21, 23, 59).toISOString(), now), "昨天 23:59");
  assert.equal(formatListTime(new Date(2026, 10, 3, 8, 7).toISOString(), now), "11-03 08:07");
  assert.equal(formatListTime(new Date(2025, 10, 3, 8, 7).toISOString(), now), "2025-11-03 08:07");
  assert.equal(formatListTime("not-a-date", now), "not-a-date");
  assert.equal(shortToken("0123456789abcdef", 5, 4), "01234…cdef");
  assert.equal(shortToken("short", 5, 4), "short");
  assert.equal(formatDuration(3600), "1 小时");
  assert.equal(formatDuration(90), "90 秒");
  assert.equal(formatBytes(2 * 1024 * 1024), "2 MiB");
  assert.equal(formatBytes(65536), "64 KiB");
  assert.equal(formatBytes(12), "12 B");
});
