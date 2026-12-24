// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

/**
 * 真实渲染验证：四份原始模板可编译，setup 覆盖全部模板绑定，并用 Vue SSR
 * 输出工作台、创建对话框、六阶段 stepper 与报告的真实 DOM 结构。
 */

import test from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { createSSRApp, h, reactive, ref, type Ref } from "vue";
import { renderToString } from "vue/server-renderer";

import { QualityCreateDialog, QualityReport, QualityStageStepper } from "../src/components.ts";
import { QualityContribution, QualityIcon, QualityView as ContributionView } from "../src/contribution.ts";
import { createTranslator } from "../src/messages.ts";
import { DIALOG_TEMPLATE, PANEL_TEMPLATE, REPORT_TEMPLATE, STEPPER_TEMPLATE } from "../src/templates.ts";
import type { CreateQualityTaskInput, QualityCheckReportView, QualityCheckStatusView, QualityCheckSummaryView, QualityTranslator } from "../src/types.ts";
import { QualityView } from "../src/view.ts";
import { createWorkbench, type QualityWorkbench } from "../src/workbench.ts";
import { doneTask, endpoints, report, skills, status, summary } from "./fixtures.ts";

const require = createRequire(import.meta.url);
const vueRequire = createRequire(require.resolve("vue/package.json"));
const { compile } = vueRequire("@vue/compiler-dom") as {
  compile: (template: string, options: { mode: "module"; prefixIdentifiers: true }) => { code: string };
};

type Bindings = Record<string, unknown>;
type SetupFn = (props: Bindings, ctx: Bindings) => Bindings;

function warningsOf(run: () => void): string[] {
  const warnings: string[] = [];
  const originalWarn = console.warn;
  console.warn = (...args: unknown[]) => warnings.push(args.join(" "));
  try {
    run();
  } finally {
    console.warn = originalWarn;
  }
  return warnings;
}

function setupOf(component: unknown, props: Bindings = {}, emit: (event: string, ...args: unknown[]) => void = () => {}): Bindings {
  const setup = (component as { setup?: SetupFn }).setup;
  if (!setup) throw new Error("component has no setup");
  let result: Bindings = {};
  warningsOf(() => {
    result = setup(props, { emit, attrs: {}, slots: {}, expose() {} });
  });
  return result;
}

function refOf<T>(bindings: Bindings, key: string): Ref<T> {
  const value = bindings[key];
  if (!value || typeof value !== "object") throw new Error(`missing ref binding ${key}`);
  return value as Ref<T>;
}

function fnOf(bindings: Bindings, key: string): (...args: unknown[]) => unknown {
  const value = bindings[key];
  if (typeof value !== "function") throw new Error(`missing function binding ${key}`);
  return value as (...args: unknown[]) => unknown;
}

function fakeHost(): { request: () => Promise<never> } {
  return {
    async request(): Promise<never> {
      throw new Error("SSR render must not perform network requests");
    },
  };
}

async function withQuietWarnings(run: () => Promise<string>): Promise<{ html: string; warnings: string[] }> {
  const warnings: string[] = [];
  const originalWarn = console.warn;
  console.warn = (...args: unknown[]) => warnings.push(args.join(" "));
  try {
    const html = await run();
    return { html, warnings };
  } finally {
    console.warn = originalWarn;
  }
}

function templateContextKeys(template: string): string[] {
  const { code } = compile(template, { mode: "module", prefixIdentifiers: true });
  const names = new Set<string>();
  for (const match of code.matchAll(/_ctx\.([A-Za-z_$][\w$]*)/g)) {
    if (match[1]) names.add(match[1]);
  }
  return [...names].sort();
}

async function renderWithBindings(component: unknown, props: Bindings, bindings: Bindings): Promise<{ html: string; warnings: string[] }> {
  const harness = { ...(component as Record<string, unknown>), setup: () => bindings };
  const app = createSSRApp({ render: () => h(harness, props) });
  return withQuietWarnings(() => renderToString(app));
}

const tr: QualityTranslator = createTranslator(() => "zh-CN");

test("原始四份模板可编译，setup 返回覆盖模板引用的全部标识符", () => {
  const panel = setupOf(QualityView, { projectId: "proj-1", projectName: "质检项目", host: fakeHost() });
  const panelKeys = templateContextKeys(PANEL_TEMPLATE);
  assert.ok(panelKeys.length >= 40, "panel template should reference many bindings");
  for (const key of panelKeys) {
    assert.ok(key in panel, `panel template references missing binding: ${key}`);
  }
  assert.ok("FILTERS" in panel && "selectedTask" in panel && "stageTitle" in panel);

  const stepper = setupOf(QualityStageStepper, { task: summary(), status: status(), tr });
  for (const key of templateContextKeys(STEPPER_TEMPLATE)) {
    if (key === "task" || key === "status" || key === "tr") continue;
    assert.ok(key in stepper, `stepper template references missing binding: ${key}`);
  }

  const qualityReport = setupOf(QualityReport, { report: report(), tr });
  for (const key of templateContextKeys(REPORT_TEMPLATE)) {
    if (key === "report" || key === "tr") continue;
    assert.ok(key in qualityReport, `report template references missing binding: ${key}`);
  }

  const dialog = setupOf(QualityCreateDialog, { endpoints, skills, tr });
  for (const key of templateContextKeys(DIALOG_TEMPLATE)) {
    if (["endpoints", "skills", "loading", "submitting", "submitError", "endpointsError", "skillsError", "tr"].includes(key)) continue;
    assert.ok(key in dialog, `dialog template references missing binding: ${key}`);
  }
});

test("QualityContribution 导出宿主约定：组件名、图标与 theme 安装钩子", () => {
  assert.equal(QualityView.name, "QualityView");
  assert.equal((ContributionView as { name?: string }).name, "QualityView");
  assert.equal(typeof QualityContribution.Icon, "function");
  assert.equal(QualityContribution.View, ContributionView);
  const icon = QualityIcon();
  assert.equal(typeof icon, "object");
  assert.ok(icon);
});

test("初始 SSR：项目级工作台壳、五种原过滤、空态与未选项目提示，不含旧自创界面", async () => {
  const host = fakeHost();
  const app = createSSRApp({ render: () => h(QualityView, { host, projectId: "", projectName: "" }) });
  const { html, warnings } = await withQuietWarnings(() => renderToString(app));
  assert.deepEqual(warnings, []);
  assert.match(html, /class="quality-panel"/);
  assert.match(html, /class="quality-header"/);
  assert.match(html, /class="quality-list"/);
  assert.match(html, /class="quality-detail"/);
  assert.match(html, /class="quality-filters"/);
  assert.match(html, /Skill 质量检查/);
  assert.ok(html.includes("静态准入 · L0"));
  for (const label of ["全部", "待启动", "进行中", "已完成", "异常"]) {
    assert.ok(html.includes(label), `filter missing: ${label}`);
  }
  const filterButtons = [...html.matchAll(/<button[^>]*class="quality-filter[^"]*"[^>]*>([^<]*)<\/button>/g)].map((match) => (match[1] ?? "").trim());
  assert.deepEqual(filterButtons, ["全部", "待启动", "进行中", "已完成", "异常"]);
  assert.match(html, /class="quality-notice">\s*先在左侧选择一个 Project，再查看它的质量检查。/);
  assert.match(html, /选择左侧任务查看详情。/);
  assert.doesNotMatch(html, /q-modal-overlay/, "初始不打开创建对话框");
  assert.doesNotMatch(html, /通过率|无结论|标记通过|标记拒绝|标记过期|evidence 条目|检查列表/);
});

test("项目工作台 SSR：任务行、状态色彩类、过滤选中与六阶段 stepper", async () => {
  const workbench = createWorkbench({ projectId: "proj-1", projectName: "质检项目", host: fakeHost() });
  const running = summary({ check_id: "chk-run", state: "running", target_skill: "audit", created_at: "2026-12-24T02:03:00Z" });
  const failed = summary({ check_id: "chk-fail", state: "failed", target_skill: "restart", verdict: null, attempts: 2 });
  const done = doneTask();
  const pending = summary({ check_id: "chk-pending", state: "pending", target_skill: "lint", verdict: null, attempts: 0 });
  workbench.tasks.value = [running, failed, done, pending];
  workbench.selectedId.value = running.check_id;
  workbench.filter.value = "active";

  const viewBindings = setupOf(QualityView, { projectId: "proj-1", projectName: "质检项目", host: fakeHost() });
  for (const [key, value] of Object.entries(workbench)) {
    if (!(key in viewBindings)) (viewBindings as Record<string, unknown>)[key] = value;
  }
  const bindings = viewBindings;
  refOf<QualityCheckSummaryView[]>(bindings, "tasks").value = [running, failed, done, pending];
  refOf<Record<string, QualityCheckStatusView>>(bindings, "statuses").value = {
    [running.check_id]: status({ check_id: running.check_id, error: { code: "tool_error", detail: "工具调用超时" }, state: "running" }),
  };
  refOf<string | null>(bindings, "selectedId").value = running.check_id;
  refOf<string>(bindings, "filter").value = "active";
  refOf<string | null>(bindings, "error").value = null;

  const { html, warnings } = await renderWithBindings(QualityView, { projectId: "proj-1" }, bindings);
  assert.deepEqual(warnings, []);
  assert.match(html, /class="quality-panel"/);
  assert.match(html, /质检项目/);
  assert.match(html, /class="quality-project">\s*Project: 质检项目/);
  assert.match(html, /chk-run/);
  // active 过滤只展示 queued/running；failed、done、pending 不在列表里。
  assert.match(html, /chk-run/);
  assert.doesNotMatch(html, /chk-fail/);
  assert.doesNotMatch(html, /chk-pending/);
  assert.doesNotMatch(html, /chk-20261224-done/);
  assert.match(html, /class="quality-filter[^"]*is-on[^"]*"[^>]*>\s*进行中/);
  assert.match(html, /class="quality-dot is-running"/);
  assert.match(html, /class="quality-row[^"]*is-on[^"]*"/);
  assert.match(html, /class="quality-error"/);
  assert.match(html, /tool_error/);
  assert.match(html, /工具调用超时/);
  assert.match(html, /class="quality-stepper"/);
  const stepClasses = [...html.matchAll(/class="(quality-step is-[a-z]+)"/g)].map((match) => match[1]);
  assert.deepEqual(stepClasses, ["quality-step is-done", "quality-step is-done", "quality-step is-active", "quality-step is-idle", "quality-step is-idle", "quality-step is-idle"]);
  assert.match(html, /3\/6/);
  assert.match(html, /deepseek-chat/);
  assert.match(html, /核对静态规则/);
  assert.match(html, /工具调用超时/);
  // running 状态：启动/重试不可用，只显示结束任务按钮。
  assert.match(html, /class="q-ui-btn is-secondary is-sm"[^>]*>\s*结束任务/);
  assert.doesNotMatch(html, /class="q-ui-btn is-secondary is-sm"[^>]*>\s*重试/);
});

test("done 报告 SSR：结论、静态检查项、证据/建议、保留项、未裁决与操作覆盖表", async () => {
  const workbench = createWorkbench({ projectId: "proj-1", projectName: "质检项目", host: fakeHost() });
  const task = doneTask();
  const sample = report();
  workbench.tasks.value = [task];
  workbench.selectedId.value = task.check_id;
  workbench.reports.value = { [task.check_id]: sample };

  const bindings = setupOf(QualityView, { projectId: "proj-1", host: fakeHost() });
  for (const [key, value] of Object.entries(workbench)) {
    if (!(key in bindings)) (bindings as Record<string, unknown>)[key] = value;
  }
  refOf<QualityCheckSummaryView[]>(bindings, "tasks").value = [task];
  refOf<string | null>(bindings, "selectedId").value = task.check_id;
  refOf<Record<string, QualityCheckReportView>>(bindings, "reports").value = { [task.check_id]: sample };
  refOf<Record<string, QualityCheckStatusView>>(bindings, "statuses").value = {};
  refOf<string>(bindings, "filter").value = "all";
  refOf<string | null>(bindings, "error").value = null;

  const { html, warnings } = await renderWithBindings(QualityView, { projectId: "proj-1" }, bindings);
  assert.deepEqual(warnings, []);
  assert.match(html, /class="quality-report"/);
  assert.match(html, /class="quality-verdict is-reject"/);
  assert.match(html, /class="quality-verdict-label">需修复/);
  assert.match(html, /模型判定仅作建议/);
  assert.match(html, /class="quality-section-title">Skill 组（六项实跑）/);
  assert.match(html, /class="quality-section-title">Operation 组（预留）/);
  assert.match(html, /覆盖：skill=implemented · operation=implemented/);
  assert.match(html, /class="quality-item is-fail"/);
  assert.match(html, /q-01/);
  assert.match(html, /触发条件明确/);
  assert.match(html, /描述里没有写清触发边界/);
  assert.match(html, /SKILL.md:12/);
  assert.match(html, /缺少 when 条件/);
  assert.match(html, /补充触发条件与反例/);
  assert.match(html, /class="quality-item is-pass"/);
  assert.match(html, /q-77/);
  assert.match(html, /需要运行时环境/);
  assert.match(html, /q-09/);
  assert.match(html, /op-01/);
  assert.match(html, /scripts\/run\.sh/);
  assert.match(html, /class="quality-evidence"/);
  assert.match(html, /report-model/);
  // 与原始 quality-panel.vue 一致：仅 failed 显示「重试」，done 无论结论如何都不可重试/启动/结束。
  assert.doesNotMatch(html, /class="q-ui-btn is-secondary is-sm"[^>]*>\s*重试/);
  // 启动按钮始终在 DOM 中但不可用（与原模板 :disabled="!canStart" 一致）。
  assert.match(html, /class="q-ui-btn is-primary is-sm" disabled>启动/);
  assert.doesNotMatch(html, /结束任务/);
  assert.doesNotMatch(html, /quality-muted">\s*正在加载报告/);
});

test("old/empty 状态与报告占位：pending 显示创建不等于执行，failed 显示失败提示", async () => {
  const pendingWorkbench = createWorkbench({ projectId: "proj-1", host: fakeHost() });
  const pending = summary({ check_id: "chk-p", state: "pending", target_skill: "lint", verdict: null, attempts: 0 });
  pendingWorkbench.tasks.value = [pending];
  pendingWorkbench.selectedId.value = pending.check_id;
  const pendingBindings = setupOf(QualityView, { projectId: "proj-1", host: fakeHost() });
  for (const [key, value] of Object.entries(pendingWorkbench)) {
    if (!(key in pendingBindings)) (pendingBindings as Record<string, unknown>)[key] = value;
  }
  refOf<QualityCheckSummaryView[]>(pendingBindings, "tasks").value = [pending];
  refOf<string | null>(pendingBindings, "selectedId").value = pending.check_id;
  const pendingRender = await renderWithBindings(QualityView, { projectId: "proj-1" }, pendingBindings);
  assert.deepEqual(pendingRender.warnings, []);
  const pendingHtml = pendingRender.html;
  assert.match(pendingHtml, /创建不等于执行：任务先进入「待启动」，启动后才占用模型与工具预算。/);
  assert.match(pendingHtml, /class="q-ui-btn is-primary is-sm"[^>]*>\s*启动/);
  assert.doesNotMatch(pendingHtml, /重试/);

  const failedWorkbench = createWorkbench({ projectId: "proj-1", host: fakeHost() });
  const failed = summary({ check_id: "chk-f", state: "failed", target_skill: "lint", verdict: null, attempts: 1 });
  failedWorkbench.tasks.value = [failed];
  failedWorkbench.selectedId.value = failed.check_id;
  const failedBindings = setupOf(QualityView, { projectId: "proj-1", host: fakeHost() });
  for (const [key, value] of Object.entries(failedWorkbench)) {
    if (!(key in failedBindings)) (failedBindings as Record<string, unknown>)[key] = value;
  }
  refOf<QualityCheckSummaryView[]>(failedBindings, "tasks").value = [failed];
  refOf<string | null>(failedBindings, "selectedId").value = failed.check_id;
  const failedRender = await renderWithBindings(QualityView, { projectId: "proj-1" }, failedBindings);
  const failedHtml = failedRender.html;
  assert.match(failedHtml, /class="q-ui-btn is-secondary is-sm"[^>]*>\s*重试/);
  assert.match(failedHtml, /class="q-ui-btn is-primary is-sm"[^>]*>\s*启动/);
  assert.match(failedHtml, /quality-note">\s*任务失败/);
});

test("QualityStageStepper 与 QualityReport 独立 SSR：节点状态、报告表格与空态", async () => {
  const stepperHtml = await withQuietWarnings(() => renderToString(createSSRApp({
    render: () => h(QualityStageStepper, { task: summary({ state: "queued" }), status: status({ state: "queued" }), tr }),
  })));
  assert.deepEqual(stepperHtml.warnings, []);
  assert.match(stepperHtml.html, /class="quality-stepper"/);
  assert.equal([...stepperHtml.html.matchAll(/class="quality-step is-/g)].length, 6);
  assert.match(stepperHtml.html, /class="quality-step is-active"/);
  assert.match(stepperHtml.html, /class="quality-step-current"/);
  assert.match(stepperHtml.html, /3\/6/);

  const reportHtml = await withQuietWarnings(() => renderToString(createSSRApp({
    render: () => h(QualityReport, { report: report({ verdict: "pass", unresolved: [] }), tr }),
  })));
  assert.deepEqual(reportHtml.warnings, []);
  assert.match(reportHtml.html, /class="quality-verdict is-pass"/);
  assert.match(reportHtml.html, /class="quality-verdict-label">通过/);
  assert.doesNotMatch(reportHtml.html, /q-09/);
  assert.match(reportHtml.html, /<table class="quality-table">/);
  assert.match(reportHtml.html, /<th scope="col">检查项/);
  assert.match(reportHtml.html, /<th scope="col">结论/);
  assert.match(reportHtml.html, /<th scope="col">位置/);
});

function dialogProps(overrides: Bindings = {}): Bindings {
  return {
    endpoints,
    skills,
    loading: false,
    submitting: false,
    submitError: null,
    endpointsError: null,
    skillsError: null,
    tr,
    ...overrides,
  };
}

test("创建对话框 SSR：模型端点下拉、按 ability 分组、搜索、默认预算与 auto_start", async () => {
  const dialog = setupOf(QualityCreateDialog, dialogProps());
  assert.equal(refOf<string>(dialog, "modelEndpoint").value, "deepseek-main", "默认选中第一个真实端点");
  assert.equal(refOf<string>(dialog, "maxTurns").value, "12");
  assert.equal(refOf<string>(dialog, "maxToolCalls").value, "40");
  assert.equal(refOf<boolean>(dialog, "autoStart").value, false);
  assert.equal(refOf<boolean>(dialog, "manualMode").value, false);
  assert.equal(refOf<Set<string>>(dialog, "expanded").value.size, 0);
  assert.equal((refOf<unknown[]>(dialog, "visibleGroups").value).length, 2);

  const closedGroup = await renderWithBindings(QualityCreateDialog, dialogProps(), dialog);
  assert.deepEqual(closedGroup.warnings, []);
  const closed = closedGroup.html;
  assert.match(closed, /class="q-modal-overlay"/);
  assert.match(closed, /class="q-modal is-lg"/);
  assert.match(closed, /role="dialog"/);
  assert.match(closed, /aria-modal="true"/);
  assert.match(closed, /aria-label="创建质量检查任务"/);
  assert.match(closed, /<select[^>]*class="q-ui-select"/);
  assert.match(closed, /<option value="">使用默认解析<\/option>/);
  assert.match(closed, /<option value="deepseek-main" selected>deepseek-main · deepseek-chat · deepseek<\/option>/);
  assert.match(closed, /<option value="glm-main">glm-main · glm-5 · zhipu<\/option>/);
  assert.match(closed, /type="search"[^>]*placeholder="搜索能力包或 Skill…"/);
  assert.match(closed, /<input value="12" type="number" class="q-ui-input">/);
  assert.match(closed, /<input value="40" type="number" class="q-ui-input">/);
  assert.match(closed, /创建后立即启动/);
  assert.match(closed, /不勾选时任务停在「待启动」/);
  assert.match(closed, /class="quality-ability-row"[^>]*>[\s\S]*?质量检查[\s\S]*?ghrah\/ability\/quality@1\.2\.0/);
  assert.match(closed, /quality-tag">\s*已安装/);
  assert.match(closed, /quality-tag">\s*内置/);
  assert.match(closed, /2 skill/);
  assert.match(closed, /class="quality-link-btn"[^>]*>\s*手动输入/);
  assert.doesNotMatch(closed, /class="quality-skill-rows"/, "分组默认折叠");
  assert.match(closed, /<input type="checkbox">/);
  assert.match(closed, /创建后立即启动/);
  assert.match(closed, /不勾选时任务停在「待启动」，直到你点启动。/);
  assert.match(closed, /未选择（只展示包含 Skill 的能力包）/);
  assert.match(closed, /class="q-modal-foot"/);

  // 展开「质量检查」并选择 audit；搜索可缩小范围。
  fnOf(dialog, "toggle")({ key: "ghrah/ability/quality@1.2.0" });
  const expanded = await renderWithBindings(QualityCreateDialog, dialogProps(), dialog);
  assert.match(expanded.html, /class="quality-skill-rows"/);
  assert.match(expanded.html, /class="quality-skill-row"[^>]*>\s*<span class="quality-skill-mark" aria-hidden="true"><\/span>\s*lint/);
  fnOf(dialog, "pick")(skills[1]);
  const pickedRender = await renderWithBindings(QualityCreateDialog, dialogProps(), dialog);
  assert.match(pickedRender.html, /class="quality-skill-row is-on"[^>]*>[\s\S]*?audit/);
  assert.match(pickedRender.html, /class="quality-picked">[\s\S]*?已选：[\s\S]*?ghrah\/ability\/quality@1\.2\.0[\s\S]*?audit/);
  refOf<string>(dialog, "search").value = "运维";
  assert.deepEqual(refOf<{ key: string }[]>(dialog, "visibleGroups").value.map((group) => group.key), ["ghrah/ability/ops@0.3.0"]);
  const searched = await renderWithBindings(QualityCreateDialog, dialogProps(), dialog);
  assert.match(searched.html, /运维检查/);
  // 搜索过滤的是能力包分组；已选标签仍保留已选 skill 信息。
  assert.doesNotMatch(searched.html, /quality-ability-meta">ghrah\/ability\/quality@1\.2\.0/);
  assert.doesNotMatch(searched.html, /quality-ability-title">质量检查/);
});

test("创建对话框：目录从加载中到达后留在真实目录选择，不粘在手填或错误态", async () => {
  const props = reactive(dialogProps({ endpoints: [], skills: [], loading: true }));
  const dialog = setupOf(QualityCreateDialog, props);
  assert.equal(refOf<boolean>(dialog, "manualMode").value, false, "首次加载不能误判为目录不可用");
  assert.equal(refOf<boolean>(dialog, "canToggleManual").value, false);
  const loading = await renderWithBindings(QualityCreateDialog, props, dialog);
  assert.deepEqual(loading.warnings, []);
  assert.match(loading.html, /class="quality-picker-empty">/);
  assert.doesNotMatch(loading.html, /quality-manual-hint|quality-ability-row|quality-link-btn/);

  // 打开对话框后目录请求同步进入 loading，再异步填充；空数组初值不能锁死手工模式。
  props.endpoints = endpoints;
  props.skills = skills;
  props.loading = false;
  assert.equal(refOf<boolean>(dialog, "manualMode").value, false);
  assert.equal(refOf<boolean>(dialog, "canToggleManual").value, true);
  const arrived = await renderWithBindings(QualityCreateDialog, props, dialog);
  assert.deepEqual(arrived.warnings, []);
  assert.match(arrived.html, /<select[^>]*class="q-ui-select"/);
  assert.match(arrived.html, /class="quality-ability-row"/);
  assert.match(arrived.html, /class="quality-link-btn"[^>]*>\s*手动输入/);
  assert.doesNotMatch(arrived.html, /quality-manual-hint/);

  // 有目录时用户仍可显式切到手工输入，也可切回。
  fnOf(dialog, "toggleManual")();
  assert.equal(refOf<boolean>(dialog, "manualMode").value, true);
  const manual = await renderWithBindings(QualityCreateDialog, props, dialog);
  assert.match(manual.html, /class="quality-picker-empty quality-manual-hint"/);
  assert.match(manual.html, /class="quality-link-btn"[^>]*>\s*返回目录选择/);
  fnOf(dialog, "toggleManual")();
  assert.equal(refOf<boolean>(dialog, "manualMode").value, false);

  // 真实失败仍立即回退手填；重试成功并拿到目录后恢复选择器，不粘在错误态。
  props.skills = [];
  props.skillsError = "HTTP 502: catalog unavailable";
  assert.equal(refOf<boolean>(dialog, "manualMode").value, true);
  assert.equal(refOf<boolean>(dialog, "canToggleManual").value, false);
  fnOf(dialog, "toggleManual")();
  assert.equal(refOf<boolean>(dialog, "manualMode").value, true, "目录不可用时不得切回空选择器");
  props.skills = skills;
  props.skillsError = null;
  assert.equal(refOf<boolean>(dialog, "manualMode").value, false);

  // 另一种真实时序：先以空目录渲染一帧，随后才开始加载并返回真实目录。
  const preloaded = reactive(dialogProps({ endpoints: [], skills: [], loading: false }));
  const late = setupOf(QualityCreateDialog, preloaded);
  assert.equal(refOf<boolean>(late, "manualMode").value, true);
  preloaded.loading = true;
  assert.equal(refOf<boolean>(late, "manualMode").value, false);
  preloaded.endpoints = endpoints;
  preloaded.skills = skills;
  preloaded.loading = false;
  assert.equal(refOf<boolean>(late, "manualMode").value, false);
  assert.equal(refOf<boolean>(late, "canToggleManual").value, true);
});

test("创建对话框提交：未选 Skill 报错、合法选择产出原 POST fields、手工 fallback 校验与提交", async () => {
  const emitted: { event: string; args: unknown[] }[] = [];
  const emit = (event: string, ...args: unknown[]): void => {
    emitted.push({ event, args });
  };
  const dialog = setupOf(QualityCreateDialog, dialogProps(), emit);
  fnOf(dialog, "submit")();
  assert.equal(emitted.length, 0, "未选择时不得提交");
  assert.equal(refOf<string | null>(dialog, "localError").value, "请先选择能力包和 Skill。");

  fnOf(dialog, "pick")(skills[0]);
  refOf<string>(dialog, "modelEndpoint").value = "";
  refOf<string>(dialog, "maxTurns").value = "12";
  refOf<string>(dialog, "maxToolCalls").value = "40";
  refOf<boolean>(dialog, "autoStart").value = true;
  fnOf(dialog, "submit")();
  assert.equal(emitted.length, 1);
  assert.equal(emitted[0]?.event, "submit");
  assert.deepEqual(emitted[0]?.args[0], {
    ability: "ghrah.ability/quality",
    ability_version: "1.2.0",
    skill: "lint",
    model_endpoint: null,
    max_turns: 12,
    max_tool_calls: 40,
    auto_start: true,
  });
  assert.equal(refOf<string | null>(dialog, "localError").value, null);

  // 有目录时也能切换手工输入并返回；手工输入优先使用自己的端点字段。
  fnOf(dialog, "toggleManual")();
  assert.equal(refOf<boolean>(dialog, "manualMode").value, true);
  fnOf(dialog, "submit")();
  assert.equal(emitted.length, 1, "手工必填缺失不提交");
  assert.equal(refOf<string | null>(dialog, "localError").value, "请填写能力包标识、版本和目标 Skill。");
  refOf<string>(dialog, "manualAbility").value = " ghrah/ability/manual ";
  refOf<string>(dialog, "manualVersion").value = " 1.0.0 ";
  refOf<string>(dialog, "manualSkill").value = " check ";
  refOf<string>(dialog, "manualEndpoint").value = " ep-manual ";
  refOf<string>(dialog, "modelEndpoint").value = "deepseek-main";
  fnOf(dialog, "submit")();
  assert.equal(emitted.length, 2);
  assert.deepEqual(emitted[1]?.args[0], {
    ability: "ghrah/ability/manual",
    ability_version: "1.0.0",
    skill: "check",
    model_endpoint: "ep-manual",
    max_turns: 12,
    max_tool_calls: 40,
    auto_start: true,
  });
  fnOf(dialog, "toggleManual")();
  assert.equal(refOf<boolean>(dialog, "manualMode").value, false, "可返回目录选择");

  emitted.length = 0;
  fnOf(dialog, "requestClose")();
  assert.deepEqual(emitted, [{ event: "close", args: [] }]);
});

test("创建对话框无目录/目录失败时自动进入手工输入并显示真实错误，不伪造选项", async () => {
  const emit = (): void => {};
  const failed = setupOf(QualityCreateDialog, dialogProps({
    endpoints: [], skills: [], endpointsError: "HTTP 502: endpoint catalog unavailable", skillsError: "HTTP 502: endpoint catalog unavailable",
  }), emit);
  assert.equal(refOf<boolean>(failed, "manualMode").value, true);
  assert.equal(refOf<boolean>(failed, "canToggleManual").value, false);
  assert.equal(refOf<boolean>(failed, "showEndpointSelect").value, false);
  const failedRender = await renderWithBindings(QualityCreateDialog, dialogProps({
    endpoints: [], skills: [], endpointsError: "HTTP 502: endpoint catalog unavailable", skillsError: "HTTP 502: endpoint catalog unavailable",
  }), failed);
  assert.deepEqual(failedRender.warnings, []);
  const failedHtml = failedRender.html;
  assert.doesNotMatch(failedHtml, /<select/, "目录失败时不得渲染伪造的下拉选项");
  assert.match(failedHtml, /模型端点目录加载失败：HTTP 502: endpoint catalog unavailable/);
  assert.match(failedHtml, /能力包目录加载失败：HTTP 502: endpoint catalog unavailable/);
  assert.match(failedHtml, /目录不可用时可手工填写真实的能力包与 Skill 标识；这里不会伪造选项。/);
  assert.match(failedHtml, /placeholder="可选，留空走默认解析"/);
  assert.match(failedHtml, /placeholder="namespace\/name"/);
  assert.match(failedHtml, /能力包标识（ability）/);
  assert.match(failedHtml, /能力包版本（ability_version）/);
  assert.match(failedHtml, /目标 Skill/);
  assert.doesNotMatch(failedHtml, /quality-ability-row/, "无目录不渲染能力包列表");
  assert.doesNotMatch(failedHtml, /quality-link-btn/, "无法切回不存在的目录选择");

  // 目录为空但无错误：也直接进入手工模式，不伪造任何能力包。
  const empty = setupOf(QualityCreateDialog, dialogProps({ endpoints: [], skills: [] }), emit);
  assert.equal(refOf<boolean>(empty, "manualMode").value, true);
  assert.equal(refOf<boolean>(empty, "canToggleManual").value, false);
  assert.equal(refOf<boolean>(empty, "showEndpointSelect").value, false);
});

test("创建对话框：仅有端点无能力包时保留端点下拉并进入手工 Skill；仅有能力包时端点手填", async () => {
  const endpointOnly = setupOf(QualityCreateDialog, dialogProps({ skills: [], endpoints }), () => {});
  assert.equal(refOf<boolean>(endpointOnly, "manualMode").value, true);
  assert.equal(refOf<boolean>(endpointOnly, "showEndpointSelect").value, true);
  assert.equal(refOf<boolean>(endpointOnly, "canToggleManual").value, false);
  const endpointOnlyHtml = (await renderWithBindings(QualityCreateDialog, dialogProps({ skills: [], endpoints }), endpointOnly)).html;
  assert.match(endpointOnlyHtml, /<select[^>]*class="q-ui-select"/);
  assert.match(endpointOnlyHtml, /deepseek-main/);
  assert.doesNotMatch(endpointOnlyHtml, /quality-ability-row/);
  assert.match(endpointOnlyHtml, /placeholder="namespace\/name"/);

  refOf<string>(endpointOnly, "manualAbility").value = "my/ability";
  refOf<string>(endpointOnly, "manualVersion").value = "1.0.0";
  refOf<string>(endpointOnly, "manualSkill").value = "custom-skill";
  const emitted: unknown[] = [];
  const endpointDialog = setupOf(QualityCreateDialog, dialogProps({ skills: [], endpoints }), (event, ...args) => {
    if (event === "submit") emitted.push(args[0]);
  });
  refOf<string>(endpointDialog, "manualAbility").value = "my/ability";
  refOf<string>(endpointDialog, "manualVersion").value = "1.0.0";
  refOf<string>(endpointDialog, "manualSkill").value = "custom-skill";
  refOf<string>(endpointDialog, "modelEndpoint").value = "glm-main";
  fnOf(endpointDialog, "submit")();
  assert.deepEqual(emitted, [{
    ability: "my/ability", ability_version: "1.0.0", skill: "custom-skill", model_endpoint: "glm-main",
    max_turns: 12, max_tool_calls: 40, auto_start: false,
  }]);

  const skillOnly = setupOf(QualityCreateDialog, dialogProps({ endpoints: [] }), () => {});
  assert.equal(refOf<boolean>(skillOnly, "manualMode").value, false);
  assert.equal(refOf<boolean>(skillOnly, "showEndpointSelect").value, false);
  const skillOnlyHtml = (await renderWithBindings(QualityCreateDialog, dialogProps({ endpoints: [] }), skillOnly)).html;
  assert.doesNotMatch(skillOnlyHtml, /<select/);
  assert.match(skillOnlyHtml, /placeholder="可选，留空走默认解析"/);
  assert.match(skillOnlyHtml, /class="quality-ability-row"/);
  assert.match(skillOnlyHtml, /quality-link-btn/);
});
