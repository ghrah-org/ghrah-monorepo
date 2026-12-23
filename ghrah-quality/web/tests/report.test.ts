import assert from "node:assert/strict";
import test from "node:test";
import type { VNode } from "vue";
import { renderReport, renderVerdictCard } from "../src/report.ts";
import type { QualityFinding, QualityReport } from "../src/model.ts";

const DIGEST = "sha256:" + "a".repeat(64);

function report(overrides: Partial<QualityReport> = {}): QualityReport {
  return {
    schema: "ghrah.quality.report/v1", report_id: "report-019c9a9c-0000-7000-8000-000000000001", inspection_id: "insp-1",
    subject: { kind: "ability_candidate", id: "cand-1", digest: DIGEST },
    policy: { id: "reviewed_text.v1", version: 1, policy_digest: "p".repeat(64), rules_digest: "r".repeat(64) },
    verdict: "pass", reasons: [], summary: "在报告列出的范围内未发现阻断项。",
    coverage: {
      declared_scope: "skill_text", complete_for_scope: true, evaluated_members: ["skills/a/SKILL.md"], not_evaluated_members: [], outside_scope_member_count: 2,
      limits: { max_skill_members: 16, max_member_bytes: 65536 },
    },
    deterministic: { status: "passed", errors: [], warnings: [], members: [] },
    advisor: { required: true, status: "succeeded", summary: "整体清楚。", findings: [] },
    created_at: "2026-12-22T07:00:00Z", expires_at: "2026-12-23T07:00:00Z", report_digest: "d".repeat(64),
    ...overrides,
  };
}

function textOf(node: unknown): string {
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(textOf).join(" ");
  if (node && typeof node === "object" && "children" in node) return textOf((node as { children?: unknown }).children);
  return "";
}

function findAll(node: VNode, className: string): VNode[] {
  const out: VNode[] = [];
  const visit = (value: unknown): void => {
    if (Array.isArray(value)) { value.forEach(visit); return; }
    if (!value || typeof value !== "object" || !("props" in value)) return;
    const vnode = value as VNode;
    if (typeof vnode.props?.class === "string" && vnode.props.class.split(" ").includes(className)) out.push(vnode);
    visit(vnode.children);
  };
  visit(node);
  return out;
}

test("三态报告可渲染并保持声明范围限定", () => {
  const vnode = renderReport(report());
  assert.equal(findAll(vnode, "quality-verdict-card")[0]?.props?.["data-tone"], "success");
  const text = textOf(vnode);
  assert.match(text, /通过/);
  assert.match(text, /未发现阻断项/);
  assert.match(text, /已检查成员/);
  assert.match(text, /范围外成员/);
  assert.match(text, /skills\/a\/SKILL\.md/);
  assert.match(text, /complete_for_scope=true/);
  assert.match(text, /不代表整个 Ability 包通过/);
});

test("未知结论与无法识别的顾问状态保持中性，不冒充通过", () => {
  const unknown = report({ verdict: "mystery", advisor: { required: true, status: "future_state" } });
  assert.equal(renderVerdictCard(unknown).props?.["data-tone"], "neutral");
  const vnode = renderReport(unknown);
  const badges = findAll(vnode, "quality-badge");
  const advisorBadge = badges.find((item) => textOf(item).includes("future_state"));
  assert.equal(advisorBadge?.props?.["data-tone"], "neutral");
  assert.match(textOf(vnode), /未将其视为通过/);
});

test("错误、警告与模型意见作为纯文本展示，不解析其中的 HTML", () => {
  const error: QualityFinding = {
    id: "f1", source: "deterministic", code: "K001", severity: "error", member: "skills/a/SKILL.md", line: 2,
    explanation: "<img src=x onerror=alert(1)>", excerpt: "<script>alert(1)</script>", suggestion: "<b>修正</b>",
  };
  const warning: QualityFinding = { id: "f2", source: "deterministic", code: "K007", severity: "warning", member: "skills/a/SKILL.md", explanation: "提示" };
  const model: QualityFinding = { id: "f3", source: "advisor", code: "TEXT_HIGH", severity: "high", member: "skills/a/SKILL.md", explanation: "需要人工判断" };
  const vnode = renderReport(report({
    verdict: "reject", reasons: ["DETERMINISTIC_ERRORS"],
    deterministic: { status: "failed", errors: [error], warnings: [warning], members: [] },
    advisor: { required: true, status: "not_run_due_to_reject", findings: [] },
  }));
  const text = textOf(vnode);
  assert.match(text, /<img src=x onerror=alert\(1\)>/);
  assert.match(text, /<script>alert\(1\)<\/script>/);
  assert.match(text, /阻断错误/);
  assert.match(text, /1 项 error · 1 项 warning/);
  assert.match(text, /未调用/);
  const serializedProps = JSON.stringify(vnode, (key, value) => key === "children" ? undefined : value);
  assert.equal(serializedProps.includes("innerHTML"), false);

  const advisor = renderReport(report({ verdict: "inconclusive", advisor: { required: true, status: "succeeded", summary: "供人工参考", findings: [model] } }));
  assert.equal(advisor.props?.["data-tone"], undefined);
  assert.match(textOf(advisor), /高严重度/);
  assert.match(textOf(advisor), /需要人工判断/);
});

test("未启用顾问和缺少报告意见都给出明确说明", () => {
  const notRequired = textOf(renderReport(report({ advisor: { required: false, status: "not_required" } })));
  assert.match(notRequired, /当前策略未启用文本顾问/);
  const failed = textOf(renderReport(report({ verdict: "inconclusive", advisor: { required: true, status: "failed", error_code: "ADVISOR_TIMEOUT" } })));
  assert.match(failed, /ADVISOR_TIMEOUT/);
  assert.match(failed, /结论由归约逻辑处理/);
});
