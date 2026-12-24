// 模板可编译/可渲染验证：静态绑定审计 + 真实 Vue 运行时 SSR。
import test from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { createSSRApp, h, ref } from "vue";
import { renderToString } from "vue/server-renderer";

import { ROOT_TEMPLATE, DETAIL_TEMPLATE } from "../src/templates.ts";
import { EvolutionView } from "../src/view.ts";
import { TaskView } from "../src/task-view.ts";
import { sampleCatalog, sampleSummary, sampleView } from "./fixtures.ts";

const require = createRequire(import.meta.url);
const vueRequire = createRequire(require.resolve("vue/package.json"));
const { compile } = vueRequire("@vue/compiler-dom");

const noopCtx = { emit() {}, attrs: {}, slots: {}, expose() {} };

/** 无组件实例时手动调用 setup，屏蔽生命周期告警并拿到绑定表。 */
function bindingsOf(component, props) {
  const warnings = [];
  const originalWarn = console.warn;
  console.warn = (...args) => warnings.push(args.join(" "));
  try {
    return { bindings: component.setup(props, noopCtx), warnings };
  } finally {
    console.warn = originalWarn;
  }
}

function templateContextKeys(template) {
  const { code } = compile(template, { mode: "module", prefixIdentifiers: true });
  const names = new Set();
  for (const match of code.matchAll(/_ctx\.([A-Za-z_$][\w$]*)/g)) names.add(match[1]);
  return [...names].sort();
}

function fakeHost() {
  return {
    request: async () => {
      throw new Error("render test should not perform network requests");
    },
    connection: { url: "http://127.0.0.1:63852/observer/events", subscribe() {}, connect() {}, disconnect() {} },
  };
}

async function withQuietWarnings(run) {
  const warnings = [];
  const originalWarn = console.warn;
  console.warn = (...args) => warnings.push(args.join(" "));
  try {
    const html = await run();
    return { html, warnings };
  } finally {
    console.warn = originalWarn;
  }
}

test("原始模板可编译，且 setup 返回覆盖模板引用的全部标识符", () => {
  const rootBindings = bindingsOf(EvolutionView, { host: fakeHost(), embedded: false }).bindings;
  const detailBindings = bindingsOf(TaskView, { view: sampleView(), busy: false, live: true }).bindings;

  const rootKeys = templateContextKeys(ROOT_TEMPLATE);
  const detailKeys = templateContextKeys(DETAIL_TEMPLATE);
  assert.ok(rootKeys.length > 30, "root template should reference many bindings");
  assert.ok(detailKeys.length > 40, "detail template should reference many bindings");

  for (const key of rootKeys) {
    assert.ok(key in rootBindings, `root template references missing binding: ${key}`);
  }
  // view/busy 是声明过的 props，运行时由 props 解析；其余必须来自 setup。
  for (const key of detailKeys) {
    if (key === "view" || key === "busy" || key === "live") continue;
    assert.ok(key in detailBindings, `detail template references missing binding: ${key}`);
  }
  assert.ok("statusColor" in rootBindings, "root sidebar uses statusColor");
});

test("EvolutionView SSR：未加载状态渲染原始壳、空态与连接 origin", async () => {
  const host = fakeHost();
  const app = createSSRApp({ render: () => h(EvolutionView, { host }) });
  const { html, warnings } = await withQuietWarnings(() => renderToString(app));
  assert.deepEqual(warnings, []);
  assert.match(html, /class="evolution-page/);
  assert.match(html, /class="topbar"/);
  assert.match(html, /class="sidebar"/);
  assert.match(html, /class="filters"/);
  assert.match(html, /class="workspace"/);
  assert.match(html, /127\.0\.0\.1:63852/);
  assert.match(html, /class="empty"/);
});

test("EvolutionView 任务列表、筛选、新建弹窗与 toast 均按原模板渲染", async () => {
  const host = fakeHost();
  const { bindings } = bindingsOf(EvolutionView, { host, embedded: true });
  const catalog = sampleCatalog();
  bindings.tasks.value = [
    { task_id: "evo-20261224-001", status: "done", ability: { full_name: "ghrah/ability/deploy-guard" }, created_at: "2026-12-24T10:00:00+08:00", live: true },
    { task_id: "evo-20261224-002", status: "running", ability: { full_name: "ghrah/ability/rollback" }, created_at: "2026-12-24T10:10:00+08:00", live: true },
    { task_id: "evo-20261224-003", status: "rejected", error_code: "E_REJECT", ability: {}, created_at: "2026-12-24T10:20:00+08:00", live: true },
  ];
  bindings.selectedId.value = "evo-20261224-001";
  bindings.selectedView.value = sampleView();
  bindings.live.value = true;
  bindings.selectedSessions.value = new Set([`${catalog.trajectories[0].project_id}\u0000${catalog.trajectories[0].session_id}`]);
  bindings.selectedAbility.value = "ghrah/ability/deploy-guard";
  bindings.catalog.trajectories = catalog.trajectories;
  bindings.catalog.abilities = catalog.abilities;
  bindings.catalog.models = catalog.models;
  bindings.modelEndpoint.value = "glm-5.3";
  bindings.taskModalOpen.value = true;
  bindings.toasts.value.push({ id: 1, message: "已刷新", kind: "ok" });

  const Harness = { ...EvolutionView, setup: () => bindings };
  const app = createSSRApp({ render: () => h(Harness, { host, embedded: true }) });
  const { html, warnings } = await withQuietWarnings(() => renderToString(app));
  assert.deepEqual(warnings, []);
  assert.match(html, /class="panel-head"/);
  assert.doesNotMatch(html, /class="topbar"/);
  assert.match(html, /evo-20261224-003/);
  assert.match(html, /ghrah\/ability\/rollback/);
  assert.match(html, /evo-detail/);
  assert.match(html, /class="overlay open"/);
  assert.match(html, /部署超时排查/);
  // SSR 会先输出动态 class 再输出静态 class（浏览器端则相反）。
  assert.match(html, /class="(?:checked trajectory-row|trajectory-row checked)"/);
  assert.match(html, /class="(?:checked ability-option|ability-option checked)"/);
  assert.match(html, /class="(?:ok toast|toast ok)"/);
  assert.match(html, /已刷新/);
  assert.match(html, /value="glm-5.3"/);
});

test("TaskView SSR：七个标签页、成员切换、原始 JSON 弹窗和报告均可渲染", async () => {
  const view = sampleView();
  const tabs = ["overview", "ingest", "analysis", "synthesis", "aggregate", "evaluation", "report"];
  const htmlByTab = {};

  for (const tab of tabs) {
    const { bindings } = bindingsOf(TaskView, { view, busy: false, live: true });
    bindings.tab.value = tab;
    // memberKey 为空时回退到第一位成员（alice）。
    if (tab === "analysis" || tab === "synthesis") bindings.memberKey.value = "";
    if (tab === "report") bindings.copied.value = "report";
    const Harness = { ...TaskView, setup: () => bindings };
    const app = createSSRApp({ render: () => h(Harness, { view, busy: false, live: true }) });
    const { html, warnings } = await withQuietWarnings(() => renderToString(app));
    assert.deepEqual(warnings, [], `tab ${tab} produced Vue warnings`);
    assert.match(html, /class="evo-detail"/);
    htmlByTab[tab] = html;
  }

  // 成员切换：显式选中 bob 后，分析与合成只展示 bob 的证据。
  for (const [tab, key] of [["analysis", "analysisBob"], ["synthesis", "synthesisBob"]]) {
    const { bindings } = bindingsOf(TaskView, { view, busy: false, live: true });
    bindings.tab.value = tab;
    bindings.memberKey.value = "bob";
    const Harness = { ...TaskView, setup: () => bindings };
    const app = createSSRApp({ render: () => h(Harness, { view, busy: false, live: true }) });
    htmlByTab[key] = (await withQuietWarnings(() => renderToString(app))).html;
  }

  // 概览：KPI、状态、阶段轨道、报告摘要与检查器。
  assert.match(htmlByTab.overview, /evo-20261224-001/);
  assert.match(htmlByTab.overview, /1\.1\.0/);
  // stageDone 按「阶段记录已落盘」计数，因此五段都已落盘时显示 5/5。
  assert.match(htmlByTab.overview, /已存 5\/5 阶段/);
  assert.match(htmlByTab.overview, /5\/5/);
  assert.match(htmlByTab.overview, /24576|24\.0 KB|24000/);
  assert.match(htmlByTab.overview, /rev 5/);
  assert.match(htmlByTab.overview, /class="evo-rail"/);

  // ingest：目标记录与参与成员。
  assert.match(htmlByTab.ingest, /traj-001/);
  assert.match(htmlByTab.ingest, /修复部署超时/);
  assert.match(htmlByTab.ingest, /skill:deploy-guard/);
  assert.match(htmlByTab.ingest, /3 called|3.*2/);

  // analysis：默认 alice 的两条记录；切换到 bob 后只显示 rec-3。
  assert.match(htmlByTab.analysis, /rec-1/);
  assert.match(htmlByTab.analysis, /rec-2/);
  assert.match(htmlByTab.analysis, /根因: 超时配置缺失 \(turns 3,7\)/);
  assert.match(htmlByTab.analysis, /成功经验文本/);
  assert.match(htmlByTab.analysis, /重试应带退避/);
  assert.doesNotMatch(htmlByTab.analysis, /rec-3/);
  assert.match(htmlByTab.analysisBob, /rec-3/);
  assert.match(htmlByTab.analysisBob, /observer/);
  assert.doesNotMatch(htmlByTab.analysisBob, /rec-1/);

  // synthesis：默认 alice 的集群、已应用/被拒补丁、变更文件；切换到 bob 只显示观察项。
  assert.match(htmlByTab.synthesis, /超时处理/);
  assert.match(htmlByTab.synthesis, /skills\/deploy-guard\/SKILL\.md/);
  assert.match(htmlByTab.synthesis, /legacy\/old\.ts/);
  assert.match(htmlByTab.synthesis, /removed_files|legacy/);
  assert.match(htmlByTab.synthesisBob, /观察项/);
  assert.doesNotMatch(htmlByTab.synthesisBob, /超时处理/);

  // aggregate：版本、成员表、告警。
  assert.match(htmlByTab.aggregate, /1\.0\.0 → 1\.1\.0/);
  assert.match(htmlByTab.aggregate, /warn-one/);
  assert.match(htmlByTab.aggregate, /sha256:0123456789abcdef/);

  // evaluation：人工复核提示、检查项、评测集、采纳动作。
  assert.match(htmlByTab.evaluation, /1\/2/);
  assert.match(htmlByTab.evaluation, /manifest/);
  assert.match(htmlByTab.evaluation, /bad schema/);
  assert.match(htmlByTab.evaluation, /eval-2026/);
  assert.match(htmlByTab.evaluation, /glm-5\.3/);
  assert.match(htmlByTab.evaluation, /class="evo-callout warn"/);

  // report：摘要、结论通知、问题/变更/版本三列与复制态。
  assert.match(htmlByTab.report, /notice one/);
  assert.match(htmlByTab.report, /知识缺口/);
  assert.match(htmlByTab.report, /2 files · 2 applied/);
  assert.match(htmlByTab.report, /class="evo-report-grid"/);

  // 原始 JSON 弹窗：rawStage 为 ingest 时展示阶段 payload，而不是整份视图。
  const { bindings } = bindingsOf(TaskView, { view, busy: false, live: true });
  bindings.openRaw("ingest");
  const Harness = { ...TaskView, setup: () => bindings };
  const app = createSSRApp({ render: () => h(Harness, { view, busy: false, live: true }) });
  const { html, warnings } = await withQuietWarnings(() => renderToString(app));
  assert.deepEqual(warnings, []);
  assert.match(html, /class="evo-raw"/);
  assert.match(html, /&quot;goal_report&quot;/);
  assert.match(html, /<option value="ingest" selected>/);
  assert.match(html, /class="evo-raw-code"/);
});

test("TaskView 将启动与取消运行放在任务头部，首屏即可看到且不在底部重复", async () => {
  const view = sampleView();
  view.capabilities = { refresh: true, start: true, retry: false, cancel: false };
  const app = createSSRApp({ render: () => h(TaskView, { view, busy: false, live: true }) });
  const { html, warnings } = await withQuietWarnings(() => renderToString(app));
  assert.deepEqual(warnings, []);

  const hero = /class="evo-hero-actions">([\s\S]*?)<\/div>/.exec(html)?.[1];
  assert.ok(hero, "任务头部应当存在操作按钮组");
  assert.match(
    hero,
    /^<button class="evo-btn primary" type="button">启动<\/button><button class="evo-btn danger" type="button" disabled>取消运行<\/button>/,
    "已创建任务的主操作应为可用的启动，取消运行保持禁用并紧随其后",
  );
  assert.match(
    hero,
    /<button class="evo-btn" type="button">原始数据<\/button><button class="evo-btn" type="button">导出报告<\/button><button class="evo-btn" type="button">刷新<\/button>$/,
    "原始数据、导出报告和刷新保持为次级工具，启动是唯一的主操作",
  );

  const inspector = html.slice(html.indexOf('class="evo-inspector"'));
  assert.doesNotMatch(inspector, /启动|取消运行|导出报告|>原始数据</, "右侧检查器不再重复运行操作");
});
