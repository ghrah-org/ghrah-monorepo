// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

/** 工作台状态机测试：假宿主记录真实请求路径/方法/body，手工定时器驱动轮询。 */

import { test } from "node:test";
import assert from "node:assert/strict";
import { createWorkbench, type QualityTimerApi, type QualityTimerHandle, type QualityTimeoutHandle } from "../src/workbench.ts";
import type { CreateQualityTaskBody, QualityCheckReportView, QualityCheckStatusView, QualityCheckSummaryView, RawEndpoint, RawGroup } from "../src/types.ts";
import { doneTask, report, status, summary } from "./fixtures.ts";

type HostCall = { path: string; method: string; body?: unknown };
type Fault = { code: string; detail: string };
type FakeState = {
  tasks: QualityCheckSummaryView[];
  statuses: Record<string, QualityCheckStatusView>;
  reports: Record<string, QualityCheckReportView>;
  rawEndpoints?: RawEndpoint[];
  rawGroups?: RawGroup[];
  faults: Record<string, Fault>;
  nextCheckId?: string;
  createdState?: QualityCheckSummaryView["state"];
};

const configPath = "/api/v1/quality/config";
const tasksPath = "/api/v1/quality/tasks";
const endpointsPath = "/api/v1/agentconf/endpoints";
const groupsPath = "/api/v1/ability-package-groups";

const rawEndpoints: RawEndpoint[] = [
  { id: "ep-1", name: "deepseek-main", model_name: "deepseek-chat", provider_name: "deepseek", api_format: "openai" },
  { id: "ep-2", name: "glm-main", model_name: "glm-5", provider_name: "zhipu", api_format: "openai" },
];
const rawGroups: RawGroup[] = [
  {
    full_name: "ghrah/ability/quality",
    namespace: "ghrah",
    name: "ability/quality",
    title: "质量检查",
    latest_version: "1.2.0",
    versions: [{ version: "1.2.0", origin: "workspace:q", is_latest: true }],
    skills: ["lint", "audit"],
  },
  {
    full_name: "ghrah/ability/ops",
    namespace: "ghrah",
    name: "ability/ops",
    title: "运维检查",
    latest_version: "0.3.0",
    versions: [{ version: "0.3.0", origin: "builtin", is_latest: true }],
    skills: ["restart"],
  },
];

function createFakeHost(initial: Partial<FakeState> = {}) {
  const state: FakeState = {
    tasks: [],
    statuses: {},
    reports: {},
    faults: {},
    rawEndpoints: rawEndpoints.map((item) => ({ ...item })),
    rawGroups: rawGroups.map((item) => ({ ...item })),
    ...initial,
  };
  if (initial.rawEndpoints === undefined && "rawEndpoints" in initial) state.rawEndpoints = initial.rawEndpoints;
  if (initial.rawGroups === undefined && "rawGroups" in initial) state.rawGroups = initial.rawGroups;
  const calls: HostCall[] = [];
  async function request(path: string, method: string = "GET", options?: { body?: unknown }): Promise<unknown> {
    calls.push({ path, method, body: options?.body });
    const fault = state.faults[path];
    if (fault) throw Object.assign(new Error(fault.detail), { code: fault.code });
    if (method === "GET" && path === configPath) return { root: "/srv/quality-root" };
    if (method === "GET" && path === endpointsPath) return { endpoints: state.rawEndpoints };
    if (method === "GET" && path === groupsPath) return { groups: state.rawGroups };
    if (method === "GET" && path.startsWith(`${tasksPath}?`)) return { items: state.tasks.map((item) => ({ ...item })) };
    const start = /^\/api\/v1\/quality\/tasks\/([^/]+)\/start$/.exec(path);
    if (method === "POST" && start) {
      const id = decodeURIComponent(start[1] ?? "");
      const next = status({ check_id: id, state: "queued", attempts: 2 });
      state.statuses[id] = next;
      state.tasks = state.tasks.map((item) => (item.check_id === id ? { ...item, state: "queued" } : item));
      return next;
    }
    const cancel = /^\/api\/v1\/quality\/tasks\/([^/]+)\/cancel$/.exec(path);
    if (method === "POST" && cancel) {
      const id = decodeURIComponent(cancel[1] ?? "");
      const next = status({ check_id: id, state: "cancelled", finished_at: "2026-12-24T10:06:00Z" });
      state.statuses[id] = next;
      state.tasks = state.tasks.map((item) => (item.check_id === id ? { ...item, state: "cancelled" } : item));
      return next;
    }
    const reportMatch = /^\/api\/v1\/quality\/tasks\/([^/]+)\/report$/.exec(path);
    if (method === "GET" && reportMatch) {
      const id = decodeURIComponent(reportMatch[1] ?? "");
      const found = state.reports[id];
      if (!found) throw Object.assign(new Error("报告尚未生成"), { code: "report_not_found" });
      return found;
    }
    if (method === "POST" && path === tasksPath) {
      const body = options?.body as CreateQualityTaskBody | undefined;
      const id = state.nextCheckId ?? "chk-created";
      const created = summary({
        check_id: id,
        state: state.createdState ?? "pending",
        ability: body?.ability ?? "",
        target_skill: body?.skill ?? "",
        project_id: body?.project_id ?? null,
        package: `${body?.ability ?? ""}@${body?.ability_version ?? ""}`,
        verdict: null,
        finished_at: null,
        error: "",
        attempts: 1,
      });
      state.tasks = [created, ...state.tasks];
      return { check_id: id };
    }
    const one = /^\/api\/v1\/quality\/tasks\/([^/]+)$/.exec(path);
    if (method === "GET" && one) {
      const id = decodeURIComponent(one[1] ?? "");
      const found = state.statuses[id];
      if (!found) throw Object.assign(new Error("质检任务不存在"), { code: "task_not_found" });
      return found;
    }
    throw Object.assign(new Error(`unexpected route ${method} ${path}`), { code: "not_found" });
  }
  return { state, calls, request, list: (): HostCall[] => calls };
}

function manualTimers() {
  let interval: (() => void) | null = null;
  let intervalMs = 0;
  let intervalCleared = false;
  let timeout: (() => void) | null = null;
  let timeoutMs = 0;
  let timeoutCleared = false;
  const handle = 101 as unknown as QualityTimerHandle;
  const timeoutHandle = 202 as unknown as QualityTimeoutHandle;
  const api: QualityTimerApi = {
    setInterval: (callback, ms) => {
      interval = callback;
      intervalMs = ms;
      intervalCleared = false;
      return handle;
    },
    clearInterval: (given) => {
      if (given === handle) intervalCleared = true;
    },
    setTimeout: (callback, ms) => {
      timeout = callback;
      timeoutMs = ms;
      timeoutCleared = false;
      return timeoutHandle;
    },
    clearTimeout: (given) => {
      if (given === timeoutHandle) timeoutCleared = true;
    },
  };
  return {
    api,
    interval: () => ({ installed: interval !== null, ms: intervalMs, cleared: intervalCleared }),
    flash: () => ({ installed: timeout !== null, ms: timeoutMs, cleared: timeoutCleared }),
    async tick(): Promise<void> {
      if (intervalCleared || interval === null) throw new Error("polling is not active");
      interval();
      await new Promise((resolve) => setTimeout(resolve, 0));
    },
    expireFlash(): void {
      timeout?.();
    },
  };
}

const createInput = {
  ability: "ghrah.ability/quality",
  ability_version: "1.2.0",
  skill: "lint",
  model_endpoint: "ep-1",
  max_turns: 12,
  max_tool_calls: 40,
  auto_start: false,
} as const;

test("loadProject：GET config 与带 limit/project_id 的任务列表，选中首项；done 自动 GET report", async () => {
  const running = summary({ check_id: "chk-run", state: "running" });
  const done = doneTask({ check_id: "chk-done" });
  const doneReport = report({ check_id: "chk-done", verdict: "pass_with_warn" });
  const host = createFakeHost({
    tasks: [running, done],
    statuses: { "chk-run": status({ check_id: "chk-run" }) },
    reports: { "chk-done": doneReport },
  });
  const timers = manualTimers();
  const wb = createWorkbench({ projectId: "proj-1", projectName: "质检项目", host, timers: timers.api });
  await wb.loadProject("proj-1");

  assert.deepEqual(host.calls.slice(0, 2), [
    { path: configPath, method: "GET", body: undefined },
    { path: `${tasksPath}?limit=100&project_id=proj-1`, method: "GET", body: undefined },
  ]);
  assert.equal(wb.root.value, "/srv/quality-root");
  assert.equal(wb.projectId.value, "proj-1");
  assert.equal(wb.projectName.value, "质检项目");
  assert.equal(wb.tasks.value.length, 2);
  assert.equal(wb.selectedId.value, "chk-run");
  assert.equal(wb.reports.value["chk-done"], undefined, "未选中的 done 任务不预拉报告");
  assert.equal(wb.activeTasks.value.length, 1);
  assert.equal(timers.interval().installed, true);
  assert.equal(timers.interval().ms, 1500);
  assert.equal(wb.error.value, null);

  await wb.selectTask("chk-done");
  assert.equal(wb.selectedId.value, "chk-done");
  assert.deepEqual(host.calls.at(-1), { path: `${tasksPath}/chk-done/report`, method: "GET", body: undefined });
  assert.deepEqual(wb.selectedReport.value, doneReport);
  assert.equal(wb.selectedTask.value?.state, "done");

  await wb.selectTask("chk-run");
  const reportCalls = host.calls.filter((call) => call.path.endsWith("/report")).length;
  assert.equal(reportCalls, 1, "非 done 或已缓存报告不重复请求");

  wb.toggleLocale();
  assert.equal(wb.locale.value, "en-US");
  assert.equal(wb.t("quality.title"), "Skill quality check");
  wb.toggleLocale();
  assert.equal(wb.locale.value, "zh-CN");
  wb.dispose();
  assert.equal(timers.interval().cleared, true);
});

test("loadProject：首项就是 done 时自动拉取报告；项目为空不请求任务/报告", async () => {
  const done = doneTask({ check_id: "chk-first" });
  const host = createFakeHost({ tasks: [done], reports: { "chk-first": report({ check_id: "chk-first" }) } });
  const timers = manualTimers();
  const wb = createWorkbench({ host, timers: timers.api });
  await wb.loadProject("proj-9");
  assert.equal(wb.selectedId.value, "chk-first");
  assert.deepEqual(host.calls.at(-1)?.path, `${tasksPath}/chk-first/report`);
  assert.equal(wb.selectedReport.value?.check_id, "chk-first");
  assert.equal(timers.interval().installed, false, "没有 active 任务不启动轮询");

  const empty = createFakeHost({ tasks: [] });
  const wbEmpty = createWorkbench({ host: empty, timers: timers.api });
  await wbEmpty.loadProject(null);
  assert.equal(empty.calls.length, 0);
  assert.equal(wbEmpty.selectedId.value, null);
});

test("openCreate：按原路径 GET endpoints 与 ability-package-groups，归一化并按 ability 分组", async () => {
  const host = createFakeHost({ tasks: [summary({ check_id: "chk-pending", state: "pending" })] });
  const wb = createWorkbench({ projectId: "proj-1", host, timers: manualTimers().api });
  await wb.loadProject("proj-1");
  await wb.openCreate();
  assert.equal(wb.dialogOpen.value, true);
  assert.equal(wb.optionsLoading.value, false);
  assert.deepEqual(host.calls.filter((c) => c.path === endpointsPath || c.path === groupsPath), [
    { path: endpointsPath, method: "GET", body: undefined },
    { path: groupsPath, method: "GET", body: undefined },
  ]);
  assert.deepEqual(wb.endpoints.value.map((item) => [item.id, item.name, item.modelName]), [
    ["ep-1", "deepseek-main", "deepseek-chat"],
    ["ep-2", "glm-main", "glm-5"],
  ]);
  assert.deepEqual(wb.skills.value.map((item) => [item.ability, item.identity, item.version, item.skill]), [
    ["ghrah/ability/quality", "ghrah.ability/quality", "1.2.0", "lint"],
    ["ghrah/ability/quality", "ghrah.ability/quality", "1.2.0", "audit"],
    ["ghrah/ability/ops", "ghrah.ability/ops", "0.3.0", "restart"],
  ]);
  assert.equal(wb.endpointsError.value, null);
  assert.equal(wb.skillsError.value, null);

  await wb.openCreate();
  assert.equal(host.calls.filter((c) => c.path === endpointsPath).length, 1, "目录已加载成功不重复请求");
  wb.closeDialog();
  assert.equal(wb.dialogOpen.value, false);
  wb.dispose();
});

test("submitCreate：POST 完整 body+project_id，刷新、选中新任务、提示并开启轮询", async () => {
  const host = createFakeHost({
    tasks: [summary({ check_id: "chk-old", state: "pending" })],
    nextCheckId: "chk-created",
    createdState: "queued",
  });
  const timers = manualTimers();
  const wb = createWorkbench({ projectId: "proj-1", host, timers: timers.api });
  await wb.loadProject("proj-1");
  await wb.openCreate();
  await wb.submitCreate({ ...createInput });

  const createdCall = host.calls.find((call) => call.method === "POST" && call.path === tasksPath);
  assert.deepEqual(createdCall?.body, {
    ability: "ghrah.ability/quality",
    ability_version: "1.2.0",
    skill: "lint",
    model_endpoint: "ep-1",
    max_turns: 12,
    max_tool_calls: 40,
    auto_start: false,
    project_id: "proj-1",
  });
  assert.equal(wb.submitting.value, false);
  assert.equal(wb.dialogOpen.value, false);
  assert.equal(wb.selectedId.value, "chk-created");
  assert.equal(wb.filter.value, "all");
  assert.equal(wb.error.value, null);
  assert.equal(wb.flash.value, "已创建任务 chk-created（排队中）");
  assert.equal(timers.flash().installed, true);
  assert.equal(timers.flash().ms, 4000);
  assert.equal(timers.interval().installed, true, "queued 任务立即开始轮询");
  const listAfterCreate = host.calls.filter((call) => call.method === "GET" && call.path.startsWith(`${tasksPath}?`));
  assert.equal(listAfterCreate.length, 2, "创建后刷新任务列表");

  timers.expireFlash();
  assert.equal(wb.flash.value, "");
  wb.dispose();
});

test("submitCreate：自定义模型中空端点以 null 提交，手动填写的 ability/version/skill 不被改写", async () => {
  const host = createFakeHost({ tasks: [], nextCheckId: "chk-manual", createdState: "pending" });
  const wb = createWorkbench({ projectId: "proj-2", host, timers: manualTimers().api });
  await wb.loadProject("proj-2");
  await wb.submitCreate({
    ability: "custom.ability/check",
    ability_version: "0.9.0",
    skill: "deep-review",
    model_endpoint: null,
    max_turns: null,
    max_tool_calls: 25,
    auto_start: true,
  });
  const body = host.calls.find((call) => call.method === "POST")?.body;
  assert.deepEqual(body, {
    ability: "custom.ability/check",
    ability_version: "0.9.0",
    skill: "deep-review",
    model_endpoint: null,
    max_turns: null,
    max_tool_calls: 25,
    auto_start: true,
    project_id: "proj-2",
  });
  assert.equal(wb.selectedId.value, "chk-manual");
  assert.equal(wb.selectedTask.value?.ability, "custom.ability/check");
  assert.equal(wb.selectedTask.value?.state, "pending");
  wb.dispose();
});

test("startSelected：POST /start，乐观 queued 后回读，flash 与轮询启动", async () => {
  const pending = summary({ check_id: "chk-p", state: "pending", attempts: 1 });
  const host = createFakeHost({ tasks: [pending] });
  const timers = manualTimers();
  const wb = createWorkbench({ projectId: "proj-1", host, timers: timers.api });
  await wb.loadProject("proj-1");
  assert.equal(wb.canStart.value, true);
  assert.equal(wb.canCancel.value, true, "原界面 pending 任务也可取消");

  await wb.startSelected();
  const startIndex = host.calls.findIndex((call) => call.path === `${tasksPath}/chk-p/start`);
  assert.notEqual(startIndex, -1);
  assert.equal(host.calls[startIndex]?.method, "POST");
  assert.equal(host.calls[startIndex]?.body, undefined, "start/cancel/retry 不发送 body");
  assert.equal(wb.busyAction.value, "");
  assert.equal(wb.error.value, null);
  assert.equal(wb.flash.value, "已启动任务 chk-p，等待状态轮询");
  assert.equal(wb.selectedTask.value?.state, "queued");
  assert.equal(wb.selectedStatus.value?.state, "queued");
  assert.equal(wb.activeTasks.value.length, 1);
  assert.equal(timers.interval().installed, true);
  assert.equal(wb.canStart.value, false);
  assert.equal(wb.canCancel.value, true);
  wb.dispose();
});

test("retrySelected：failed 任务重试沿用 POST /tasks/{id}/start，body 为空", async () => {
  const failed = summary({ check_id: "chk-f", state: "failed", attempts: 3, error: "旧错误" });
  const host = createFakeHost({ tasks: [failed] });
  const timers = manualTimers();
  const wb = createWorkbench({ projectId: "proj-1", host, timers: timers.api });
  await wb.loadProject("proj-1");
  assert.equal(wb.canRetry.value, true);
  assert.equal(wb.canStart.value, false);

  await wb.retrySelected();
  const startCall = host.calls.find((call) => call.path === `${tasksPath}/chk-f/start`);
  assert.equal(startCall?.method, "POST");
  assert.equal(startCall?.body, undefined);
  assert.equal(host.calls.some((call) => call.path.includes("/retry")), false, "不存在 /retry 路径");
  assert.equal(wb.flash.value, "已提交重试任务 chk-f，从头开始执行");
  assert.equal(wb.selectedTask.value?.state, "queued");
  assert.equal(timers.interval().installed, true);
  wb.dispose();
});

test("retry 失败：保留真实错误，并回读后端状态恢复为 failed（不被 refresh 清空）", async () => {
  const failed = summary({ check_id: "chk-f", state: "failed", error: "旧错误" });
  const host = createFakeHost({ tasks: [failed] });
  host.state.faults[`${tasksPath}/chk-f/start`] = { code: "endpoint_unavailable", detail: "模型端点不可用" };
  const timers = manualTimers();
  const wb = createWorkbench({ projectId: "proj-1", host, timers: timers.api });
  await wb.loadProject("proj-1");

  await wb.retrySelected();
  assert.equal(wb.error.value, "模型端点不可用");
  assert.equal(wb.busyAction.value, "");
  assert.equal(wb.selectedTask.value?.state, "failed", "刷新回读真实失败状态，而非停留乐观 queued");
  assert.equal(wb.flash.value, "", "失败不显示已提交重试的乐观提示");
  const listCalls = host.calls.filter((call) => call.method === "GET" && call.path.startsWith(`${tasksPath}?`));
  assert.equal(listCalls.length, 2);
  assert.equal(timers.interval().installed, false);
  wb.dispose();
});

test("cancelSelected：POST /cancel，刷新后停止轮询并提示；失败保留错误", async () => {
  const running = summary({ check_id: "chk-run", state: "running" });
  const host = createFakeHost({ tasks: [running], statuses: { "chk-run": status({ check_id: "chk-run" }) } });
  const timers = manualTimers();
  const wb = createWorkbench({ projectId: "proj-1", host, timers: timers.api });
  await wb.loadProject("proj-1");
  assert.equal(timers.interval().installed, true);
  assert.equal(wb.canCancel.value, true);

  await wb.cancelSelected();
  const cancelCall = host.calls.find((call) => call.path === `${tasksPath}/chk-run/cancel`);
  assert.equal(cancelCall?.method, "POST");
  assert.equal(cancelCall?.body, undefined);
  assert.equal(wb.error.value, null);
  assert.equal(wb.flash.value, "已结束任务 chk-run");
  assert.equal(wb.selectedTask.value?.state, "cancelled");
  assert.equal(wb.activeTasks.value.length, 0);
  assert.equal(timers.interval().cleared, true, "取消后无 active 任务时停止轮询");
  assert.equal(wb.canCancel.value, false);

  // 再次取消已停止的任务：后端返回真实冲突错误，不覆盖本地真实状态。
  host.state.faults[`${tasksPath}/chk-run/cancel`] = { code: "conflict", detail: "任务已结束，无法取消" };
  await wb.cancelSelected();
  assert.equal(wb.error.value, "任务已结束，无法取消");
  assert.equal(wb.flash.value, "已结束任务 chk-run", "失败不更新成功提示");
  wb.dispose();
});

test("轮询：tick 时逐个 GET 任务状态、刷新列表、done 后 GET report 并停止定时器", async () => {
  const running = summary({ check_id: "chk-run", state: "running" });
  const host = createFakeHost({
    tasks: [running],
    statuses: { "chk-run": status({ check_id: "chk-run" }) },
    reports: { "chk-run": report({ check_id: "chk-run", verdict: "pass_with_warn" }) },
  });
  const timers = manualTimers();
  const wb = createWorkbench({ projectId: "proj-1", host, timers: timers.api });
  await wb.loadProject("proj-1");
  const callsBefore = host.calls.length;

  // 第一次 tick：仍在运行，状态写回 statuses，轮询继续。
  let current = status({ check_id: "chk-run", progress: { items_total: 6, items_done: 4, current: "执行静态规则" } });
  host.state.statuses["chk-run"] = current;
  await timers.tick();
  assert.deepEqual(host.calls.slice(callsBefore).map((call) => `${call.method} ${call.path}`), [
    `GET ${tasksPath}/chk-run`,
    `GET ${tasksPath}?limit=100&project_id=proj-1`,
  ]);
  assert.deepEqual(wb.selectedStatus.value?.progress, current.progress);
  assert.equal(timers.interval().cleared, false);
  assert.equal(wb.selectedReport.value, undefined);

  // 第二次 tick 前任务已完成：状态/列表/报告三处契约全部更新，并停止轮询。
  current = status({ check_id: "chk-run", state: "done", progress: { items_total: 6, items_done: 6, current: "" } });
  host.state.statuses["chk-run"] = current;
  host.state.tasks = [doneTask({ check_id: "chk-run" })];
  const beforeDone = host.calls.length;
  await timers.tick();
  assert.deepEqual(host.calls.slice(beforeDone).map((call) => `${call.method} ${call.path}`), [
    `GET ${tasksPath}/chk-run`,
    `GET ${tasksPath}?limit=100&project_id=proj-1`,
    `GET ${tasksPath}/chk-run/report`,
  ]);
  assert.equal(wb.selectedTask.value?.state, "done");
  assert.equal(wb.selectedReport.value?.verdict, "pass_with_warn");
  assert.equal(wb.activeTasks.value.length, 0);
  assert.equal(timers.interval().cleared, true);
  wb.dispose();
});

test("轮询：状态请求失败记录真实错误，列表刷新失败保留已有任务并暴露错误", async () => {
  const running = summary({ check_id: "chk-run", state: "running" });
  const host = createFakeHost({ tasks: [running], statuses: { "chk-run": status({ check_id: "chk-run" }) } });
  const timers = manualTimers();
  const wb = createWorkbench({ projectId: "proj-1", host, timers: timers.api });
  await wb.loadProject("proj-1");

  host.state.faults[`${tasksPath}/chk-run`] = { code: "task_not_found", detail: "质检任务不存在" };
  await timers.tick();
  assert.equal(wb.error.value, "质检任务不存在");
  assert.equal(wb.tasks.value.length, 1, "状态失败不丢弃列表");
  assert.equal(timers.interval().cleared, false, "仍 active 时继续轮询");

  host.state.faults[`${tasksPath}?limit=100&project_id=proj-1`] = { code: "unavailable", detail: "任务列表暂不可用" };
  await wb.refresh();
  assert.equal(wb.error.value, "任务列表暂不可用");
  assert.equal(wb.tasks.value.length, 1);
  assert.equal(wb.loading.value, false);
  wb.dispose();
});

test("selector 适配：目录失败显示真实错误并允许手工填写提交，不伪造选项", async () => {
  const host = createFakeHost({
    tasks: [summary({ check_id: "chk-pending", state: "pending" })],
    rawEndpoints: undefined,
    rawGroups: undefined,
    nextCheckId: "chk-manual",
  });
  host.state.faults[endpointsPath] = { code: "not_found", detail: "独立部署未提供模型端点目录" };
  host.state.faults[groupsPath] = { code: "unavailable", detail: "能力包目录查询失败" };
  const timers = manualTimers();
  const wb = createWorkbench({ projectId: "proj-1", host, timers: timers.api });
  await wb.loadProject("proj-1");
  await wb.openCreate();

  assert.equal(wb.dialogOpen.value, true);
  assert.equal(wb.optionsLoading.value, false);
  assert.deepEqual(wb.endpoints.value, [], "失败时不伪造端点选项");
  assert.deepEqual(wb.skills.value, [], "失败时不伪造技能选项");
  assert.equal(wb.endpointsError.value, "独立部署未提供模型端点目录");
  assert.equal(wb.skillsError.value, "能力包目录查询失败");
  assert.equal(host.calls.some((call) => call.path === endpointsPath), true, "仍优先请求原路径");
  assert.equal(host.calls.some((call) => call.path === groupsPath), true);

  await wb.submitCreate({
    ability: "ghrah.ability/quality",
    ability_version: "1.2.0",
    skill: "lint",
    model_endpoint: null,
    max_turns: 12,
    max_tool_calls: 40,
    auto_start: false,
  });
  const body = host.calls.find((call) => call.method === "POST" && call.path === tasksPath)?.body;
  assert.deepEqual(body, {
    ability: "ghrah.ability/quality",
    ability_version: "1.2.0",
    skill: "lint",
    model_endpoint: null,
    max_turns: 12,
    max_tool_calls: 40,
    auto_start: false,
    project_id: "proj-1",
  });
  assert.equal(wb.dialogOpen.value, false);
  assert.equal(wb.selectedId.value, "chk-manual");
  assert.equal(wb.error.value, null, "手填 fallback 后提交成功");
  wb.dispose();
});

test("selector 适配：静态配置 endpoints/skills 不请求原路径；catalogUrl 请求一次目录", async () => {
  const host = createFakeHost({ tasks: [] });
  const staticWb = createWorkbench({
    projectId: "proj-1",
    host,
    config: { endpoints: rawEndpoints, skills: { groups: rawGroups } },
    timers: manualTimers().api,
  });
  await staticWb.loadProject("proj-1");
  await staticWb.openCreate();
  assert.equal(host.calls.some((call) => call.path === endpointsPath || call.path === groupsPath), false);
  assert.equal(staticWb.endpoints.value.length, 2);
  assert.equal(staticWb.skills.value.length, 3);
  assert.equal(staticWb.endpointsError.value, null);
  staticWb.dispose();

  const seenUrls: string[] = [];
  const remoteHost = createFakeHost({ tasks: [] });
  const remoteWb = createWorkbench({
    projectId: "proj-1",
    host: remoteHost,
    config: { catalogUrl: "/quality-catalog.json" },
    timers: manualTimers().api,
    fetchImpl: async (url) => {
      seenUrls.push(url);
      return {
        ok: true,
        status: 200,
        json: async () => ({
          endpoints: [{ id: "ep-r", name: "remote", model_name: "m", provider_name: "p", api_format: "openai" }],
          skills: { groups: [rawGroups[1]] },
        }),
      };
    },
  });
  await remoteWb.loadProject("proj-1");
  await remoteWb.openCreate();
  assert.deepEqual(seenUrls, ["/quality-catalog.json"]);
  assert.deepEqual(remoteWb.endpoints.value.map((item) => item.id), ["ep-r"]);
  assert.deepEqual(remoteWb.skills.value.map((item) => item.skill), ["restart"]);
  assert.equal(remoteHost.calls.some((call) => call.path === endpointsPath || call.path === groupsPath), false);
  remoteWb.dispose();
});
