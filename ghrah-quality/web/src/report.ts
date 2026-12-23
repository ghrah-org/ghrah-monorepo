import { h, type VNode } from "vue";
import {
  advisorLabel,
  advisorTone,
  formatBytes,
  formatDateTime,
  severityLabel,
  severityTone,
  shortToken,
  subjectKindLabel,
  verdictLabel,
  verdictTone,
} from "./format.ts";
import { icon } from "./icons.ts";
import type { QualityFinding, QualityReport } from "./model.ts";

function badgeTone(tone: string): string {
  return tone;
}

/** 结论由后端报告给出；这里只做三态展示，未知值保持中性。 */
export function renderVerdictCard(report: QualityReport): VNode {
  const tone = verdictTone(report.verdict);
  const known = report.verdict === "pass" || report.verdict === "reject" || report.verdict === "inconclusive";
  const iconName = report.verdict === "pass" ? "check" : report.verdict === "reject" ? "cross" : report.verdict === "inconclusive" ? "minus" : "info";
  const summary = known ? report.summary || "报告未提供结论说明。" : "报告结论值未被当前页面识别；未将其视为通过，请以原始报告与后端语义为准。";
  return h("section", { class: "quality-verdict-card", "data-tone": tone, "aria-label": "检查结论" }, [
    h("div", { class: "quality-verdict-icon" }, [icon(iconName)]),
    h("div", { class: "quality-verdict-copy" }, [
      h("div", { class: "quality-verdict-line" }, [
        h("strong", verdictLabel(report.verdict)),
        h("span", "VERDICT"),
        h("span", { class: "quality-verdict-code" }, report.verdict),
      ]),
      h("p", summary),
      report.reasons.length > 0 && h("div", { class: "quality-reasons", "aria-label": "稳定原因码" }, report.reasons.map((reason) =>
        h("span", { key: reason, class: "quality-badge" }, reason))),
    ]),
  ]);
}

function renderMeta(report: QualityReport): VNode {
  const policy = report.policy;
  return h("div", { class: "quality-meta-grid" }, [
    h("div", { class: "quality-meta-card" }, [
      h("small", "受检快照"),
      h("strong", { title: `${report.subject.kind}:${report.subject.id}` }, `${subjectKindLabel(report.subject.kind)} · ${shortToken(report.subject.id, 16, 6)}`),
      h("span", { title: report.subject.digest }, `摘要 ${shortToken(report.subject.digest, 18, 6)}`),
    ]),
    h("div", { class: "quality-meta-card" }, [
      h("small", "策略与规则版本"),
      h("strong", `${policy.id} · v${policy.version}`),
      h("span", { title: `policy ${policy.policy_digest} · rules ${policy.rules_digest}` }, `policy ${shortToken(policy.policy_digest, 12, 4)} · rules ${shortToken(policy.rules_digest, 12, 4)}`),
    ]),
    h("div", { class: "quality-meta-card" }, [
      h("small", "不可变报告"),
      h("strong", { title: report.report_digest }, `report ${shortToken(report.report_id, 12, 4)}`),
      h("span", { title: `摘要 ${report.report_digest}` }, `生成 ${formatDateTime(report.created_at)} · 有效至 ${formatDateTime(report.expires_at)}`),
    ]),
  ]);
}

function renderCoverage(report: QualityReport): VNode {
  const coverage = report.coverage;
  const evaluated = Array.isArray(coverage.evaluated_members) ? coverage.evaluated_members : [];
  const notEvaluated = Array.isArray(coverage.not_evaluated_members) ? coverage.not_evaluated_members : [];
  const complete = coverage.complete_for_scope === true;
  const limits = coverage.limits ?? {};
  const memberLimit = typeof limits.max_skill_members === "number" ? limits.max_skill_members : null;
  const byteLimit = typeof limits.max_member_bytes === "number" ? limits.max_member_bytes : null;
  return h("section", { class: "quality-report-section", "aria-labelledby": "quality-coverage-title" }, [
    h("div", { class: "quality-report-section-header quality-coverage-top" }, [
      h("div", {}, [
        h("h4", { id: "quality-coverage-title" }, "覆盖范围"),
        h("p", "只报告实际完整检查的 Skill 成员；未读取或未评估的部分不会被算作通过。"),
      ]),
      h("span", { class: "quality-badge", "data-tone": complete ? "success" : "warning" }, `${complete ? "声明范围内完整" : "声明范围内不完整"} complete_for_scope=${complete}`),
    ]),
    h("div", { class: "quality-section-panel" }, [
      h("div", { class: "quality-coverage-stats" }, [
        h("div", { class: "quality-stat" }, [h("strong", String(evaluated.length)), h("span", "已检查成员")]),
        h("div", { class: "quality-stat" }, [h("strong", { "data-nonzero": notEvaluated.length ? "warn" : undefined }, String(notEvaluated.length)), h("span", "未评估成员")]),
        h("div", { class: "quality-stat" }, [h("strong", { "data-nonzero": coverage.outside_scope_member_count ? "warn" : undefined }, String(coverage.outside_scope_member_count ?? 0)), h("span", "范围外成员")]),
      ]),
      evaluated.length > 0 && h("div", { class: "quality-member-list", "aria-label": "已完整检查的成员" }, evaluated.map((member) =>
        h("span", { key: `evaluated:${member}`, class: "quality-chip" }, [icon("check"), member]))),
      notEvaluated.length > 0 && h("div", { class: "quality-member-list", "aria-label": "未评估成员" }, notEvaluated.map((entry, index) => {
        const member = typeof entry.member === "string" ? entry.member : `未命名成员 ${index + 1}`;
        const reason = typeof entry.reason === "string" ? ` · ${entry.reason}` : "";
        return h("span", { key: `not-evaluated:${member}:${index}`, class: "quality-chip", "data-tone": "warning" }, [icon("minus"), `${member}${reason}`]);
      })),
      h("p", { class: "quality-coverage-note" }, [
        icon("info"),
        h("span", {}, [
          h("strong", "complete_for_scope 只指策略声明的 skill_text 范围；"),
          "范围外条目未读取正文，不代表整个 Ability 包通过。",
        ]),
      ]),
      h("p", { class: "quality-limit-line" }, [
        `声明范围 ${coverage.declared_scope}`,
        memberLimit !== null ? ` · 上限 ${memberLimit} 个 Skill` : "",
        byteLimit !== null ? ` · 单成员 ${formatBytes(byteLimit)}` : "",
      ]),
    ]),
  ]);
}

function renderFinding(finding: QualityFinding, index: number): VNode {
  const tone = severityTone(finding.severity);
  const location = finding.member + (typeof finding.line === "number" ? ` · 第 ${finding.line} 行` : "");
  return h("article", { key: `${finding.id ?? finding.code}:${index}`, class: "quality-finding", "data-tone": tone }, [
    h("div", { class: "quality-finding-head" }, [
      h("span", { class: "quality-badge", "data-tone": badgeTone(tone) }, `${severityLabel(finding.severity)} · ${finding.severity}`),
      h("strong", { class: "quality-mono" }, finding.code),
      h("span", { class: "quality-finding-location" }, `${finding.source ? `${finding.source} · ` : ""}${location}`),
    ]),
    h("p", { class: "quality-finding-explanation" }, finding.explanation),
    typeof finding.excerpt === "string" && finding.excerpt.length > 0 && h("pre", { class: "quality-finding-excerpt", "aria-label": "相关原文摘录" }, finding.excerpt),
    typeof finding.suggestion === "string" && finding.suggestion.length > 0 && h("p", { class: "quality-finding-suggestion" }, [icon("bulb"), h("span", {}, [h("strong", "建议："), finding.suggestion])]),
  ]);
}

function renderDeterministic(report: QualityReport): VNode {
  const errors = Array.isArray(report.deterministic?.errors) ? report.deterministic.errors : [];
  const warnings = Array.isArray(report.deterministic?.warnings) ? report.deterministic.warnings : [];
  const findings = [...errors, ...warnings];
  const count = findings.length;
  const tone = errors.length ? "danger" : warnings.length ? "warning" : "neutral";
  const countText = errors.length ? `${errors.length} 项 error · ${warnings.length} 项 warning` : warnings.length ? `${warnings.length} 项 warning` : "0 项发现";
  return h("section", { class: "quality-report-section", "aria-labelledby": "quality-deterministic-title" }, [
    h("div", { class: "quality-report-header quality-coverage-top" }, [
      h("div", {}, [
        h("h3", { id: "quality-deterministic-title" }, "确定性检查"),
        h("p", "规则是纯函数：error 表示确定的结构或内容缺陷，warn 只是可读但可疑的提示，不设数值评分。"),
      ]),
      h("span", { class: "quality-badge", "data-tone": tone }, count > 0 ? countText : "0 项发现"),
    ]),
    count === 0
      ? h("div", { class: "quality-section-panel" }, [h("div", { class: "quality-ok-line" }, [icon("check"), "确定性规则未发现 error 或 warn。"])])
      : h("div", { class: "quality-section-panel" }, [h("div", { class: "quality-findings" }, findings.map(renderFinding))]),
  ]);
}

function renderAdvisor(report: QualityReport): VNode {
  const advisor = report.advisor;
  const status = advisor.status || (advisor.required ? "pending" : "not_required");
  const tone = advisorTone(status);
  const findings = Array.isArray(advisor.findings) ? advisor.findings : [];
  const badge = status === "succeeded" ? `${advisorLabel(status)} · ${findings.length} 项发现` : advisorLabel(status);
  let body: VNode;
  if (!advisor.required || status === "not_required") {
    body = h("div", { class: "quality-section-panel" }, [h("div", { class: "quality-ok-line" }, [icon("info"), "当前策略未启用文本顾问，结论只由确定性规则与覆盖范围归约。"])]);
  } else if (status === "not_run_due_to_reject") {
    body = h("div", { class: "quality-section-panel" }, [h("div", { class: "quality-ok-line" }, [icon("info"), "确定性检查已经足以拒绝，本报告未调用文本顾问。"])]);
  } else if (status === "succeeded") {
    body = h("div", { class: "quality-section-panel" }, [
      typeof advisor.summary === "string" && advisor.summary && h("p", { class: "quality-advisor-summary" }, advisor.summary),
      findings.length > 0
        ? h("div", { class: "quality-findings" }, findings.map(renderFinding))
        : h("div", { class: "quality-ok-line" }, [icon("check"), "文本顾问已完成审阅，没有提出需要展示的意见。"]),
      advisorMeta(advisor),
    ]);
  } else if (status === "failed" || status === "cancelled") {
    const reason = advisor.error_code ? `原因码 ${advisor.error_code}。` : "报告未提供原因码。";
    body = h("div", { class: "quality-section-panel" }, [
      h("div", { class: "quality-ok-line" }, [icon("info"), `${status === "cancelled" ? "文本顾问已取消" : "文本顾问未成功完成"}，${reason}这不计入通过，结论由归约逻辑处理。`]),
      advisorMeta(advisor),
    ]);
  } else if (status === "pending" || status === "running") {
    body = h("div", { class: "quality-section-panel" }, [
      h("div", { class: "quality-ok-line" }, [h("span", { class: "quality-spinner", "aria-hidden": "true" }), status === "pending" ? "等待开始文本审阅。" : "文本顾问正在审阅。"]),
      advisorMeta(advisor),
    ]);
  } else {
    body = h("div", { class: "quality-section-panel" }, [
      h("div", { class: "quality-ok-line" }, [icon("info"), "文本顾问状态未被当前页面识别；未将其视为已完成或通过，请以后端记录为准。"]),
      advisorMeta(advisor),
    ]);
  }
  return h("section", { class: "quality-report-section", "aria-labelledby": "quality-advisor-title" }, [
    h("div", { class: "quality-report-header quality-coverage-top" }, [
      h("div", {}, [
        h("h3", { id: "quality-advisor-title" }, "文本顾问"),
        h("p", "受管模型只提供 schema 约束的结构化意见，不参与 verdict 归约；中、低严重度意见不阻断通过。"),
      ]),
      h("span", { class: "quality-badge", "data-tone": tone }, badge),
    ]),
    body,
  ]);
}

function advisorMeta(advisor: QualityReport["advisor"]): VNode | null {
  const parts: string[] = [];
  if (typeof advisor.model === "string" && advisor.model) parts.push(`模型 ${advisor.model}`);
  if (typeof advisor.model_call_id === "string" && advisor.model_call_id) parts.push(`调用 ${shortToken(advisor.model_call_id, 16, 6)}`);
  if (!parts.length) return null;
  return h("div", { class: "quality-advisor-meta" }, parts.map((part) => h("span", { key: part }, part)));
}

/** 组合报告的可访问区块。报告文本一律作为文本节点渲染，不解析 HTML。 */
export function renderReport(report: QualityReport): VNode {
  return h("div", { class: "quality-report", "aria-label": "不可变检查报告" }, [
    renderVerdictCard(report),
    renderMeta(report),
    renderCoverage(report),
    renderDeterministic(report),
    renderAdvisor(report),
  ]);
}
