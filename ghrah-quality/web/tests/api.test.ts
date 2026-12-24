// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

/** `/api/v1/quality` 契约：路径、查询参数、body、host/fetch 传输、目录加载与错误映射。 */

import test from "node:test";
import assert from "node:assert/strict";

import {
  ENDPOINTS_PATH,
  QualityApiError,
  SKILLS_PATH,
  createFetchTransport,
  createHostTransport,
  createQualityApi,
  createTaskBody,
  errorText,
  normalizeEndpoints,
  normalizeSkills,
  parseErrorPayload,
  pickVersion,
  reportPath,
  taskActionPath,
  taskPath,
  tasksPath,
  toQualityApiError,
  type FetchInitLike,
  type FetchLike,
  type QualityRequestHost,
  type QualityRequestInit,
  type QualityTransport,
} from "../src/api.ts";
import type {
  CreateQualityTaskInput,
  QualityCheckReportView,
  RawEndpointsPayload,
  RawGroup,
  RawGroupsPayload,
} from "../src/types.ts";

const malformedEndpoints: unknown = {};
const malformedGroups: unknown = {};

type Recorded = { path: string; init?: QualityRequestInit };

function recordingTransport(payloads: unknown[]): { transport: QualityTransport; calls: Recorded[] } {
  const calls: Recorded[] = [];
  let index = 0;
  const transport: QualityTransport = {
    async request(path: string, init?: QualityRequestInit): Promise<unknown> {
      calls.push(init === undefined ? { path } : { path, init });
      const payload = payloads[index] ?? {};
      index += 1;
      return payload;
    },
  };
  return { transport, calls };
}

test("路径构造保留原 `/api/v1/quality` 契约与查询编码", () => {
  assert.equal(tasksPath(null), "/api/v1/quality/tasks?limit=100");
  assert.equal(tasksPath("project-1"), "/api/v1/quality/tasks?limit=100&project_id=project-1");
  assert.equal(tasksPath("project A/1", 25), "/api/v1/quality/tasks?limit=25&project_id=project+A%2F1");
  assert.equal(taskPath("chk-1"), "/api/v1/quality/tasks/chk-1");
  assert.equal(taskPath("a/b c"), "/api/v1/quality/tasks/a%2Fb%20c");
  assert.equal(taskActionPath("chk-1", "start"), "/api/v1/quality/tasks/chk-1/start");
  assert.equal(taskActionPath("chk-1", "cancel"), "/api/v1/quality/tasks/chk-1/cancel");
  assert.equal(reportPath("chk-1"), "/api/v1/quality/tasks/chk-1/report");
  assert.equal(ENDPOINTS_PATH, "/api/v1/agentconf/endpoints");
  assert.equal(SKILLS_PATH, "/api/v1/ability-package-groups");
});

test("createTaskBody 原样保留输入并追加 project_id，null 字段不省略", () => {
  const input: CreateQualityTaskInput = {
    ability: "ghrah/ability/quality",
    ability_version: "1.2.0",
    skill: "lint",
    model_endpoint: null,
    max_turns: 12,
    max_tool_calls: 40,
    auto_start: true,
  };
  const body = createTaskBody(input, "proj-9");
  assert.deepEqual(body, {
    ability: "ghrah/ability/quality",
    ability_version: "1.2.0",
    skill: "lint",
    model_endpoint: null,
    max_turns: 12,
    max_tool_calls: 40,
    auto_start: true,
    project_id: "proj-9",
  });
  assert.equal("project_id" in input, false, "输入对象不应被修改");
});

test("嵌入 Observer：host.request 收到原路径、原方法、原 body 与 token 由 host 管理", async () => {
  const calls: { path: string; method: string; options: unknown }[] = [];
  const host: QualityRequestHost = {
    async request(path: string, method = "GET", options?: unknown): Promise<unknown> {
      calls.push({ path, method, options });
      if (path === "/api/v1/quality/config") return { root: "/srv/quality" };
      if (path.startsWith("/api/v1/quality/tasks?")) return { items: [{ check_id: "c1", state: "done" }] };
      if (path === "/api/v1/quality/tasks") return { check_id: "c2" };
      if (path === "/api/v1/quality/tasks/c1") return { check_id: "c1", state: "done" };
      if (path === "/api/v1/quality/tasks/c1/start") return { check_id: "c1", state: "queued" };
      if (path === "/api/v1/quality/tasks/c1/cancel") return { check_id: "c1", state: "cancelled" };
      if (path === "/api/v1/quality/tasks/c1/report") return { check_id: "c1", verdict: "pass" };
      return {};
    },
  };
  const api = createQualityApi(createHostTransport(host));
  assert.deepEqual(await api.getConfig(), { root: "/srv/quality" });
  assert.equal((await api.listTasks("proj-1")).length, 1);
  const input: CreateQualityTaskInput = {
    ability: "ghrah/ability/quality",
    ability_version: "1.0.0",
    skill: "lint",
    model_endpoint: "endpoint-a",
    max_turns: 12,
    max_tool_calls: 40,
    auto_start: false,
  };
  assert.deepEqual(await api.createTask(input, "proj-1"), { check_id: "c2" });
  await api.startTask("c1");
  await api.cancelTask("c1");
  await api.getReport("c1");

  assert.deepEqual(calls.map((call) => [call.method, call.path]), [
    ["GET", "/api/v1/quality/config"],
    ["GET", "/api/v1/quality/tasks?limit=100&project_id=proj-1"],
    ["POST", "/api/v1/quality/tasks"],
    ["POST", "/api/v1/quality/tasks/c1/start"],
    ["POST", "/api/v1/quality/tasks/c1/cancel"],
    ["GET", "/api/v1/quality/tasks/c1/report"],
  ]);
  const createCall = calls[2];
  assert.deepEqual(createCall?.options, { body: { ...input, project_id: "proj-1" } });
  assert.equal(calls[3]?.options, undefined, "start 不带 body");
  assert.equal(calls[4]?.options, undefined, "cancel 不带 body");
});

test("quality API 将查询结果归一化成面板使用的响应", async () => {
  const report: QualityCheckReportView = { check_id: "c1", verdict: "pass" };
  const { transport, calls } = recordingTransport([
    { root: "/srv/quality" },
    { items: [{ check_id: "c1", state: "done" }], total: 1 },
    { check_id: "c1", state: "done" },
    { check_id: "c3" },
    { check_id: "c1", state: "queued" },
    { check_id: "c1", state: "cancelled" },
    report,
    { endpoints: [{ id: "e1", name: "local", model_name: "glm", provider_name: "p", api_format: "openai" }] },
    { groups: [] },
  ]);
  const api = createQualityApi(transport);
  assert.deepEqual(await api.getConfig(), { root: "/srv/quality" });
  assert.deepEqual(await api.listTasks("proj-1"), [{ check_id: "c1", state: "done" }]);
  assert.deepEqual(await api.getTask("c1"), { check_id: "c1", state: "done" });
  assert.deepEqual(await api.createTask({
    ability: "a", ability_version: "1", skill: "s", model_endpoint: null,
    max_turns: 12, max_tool_calls: 40, auto_start: true,
  }, "proj-1"), { check_id: "c3" });
  assert.equal((await api.startTask("c1")).state, "queued");
  assert.equal((await api.cancelTask("c1")).state, "cancelled");
  assert.deepEqual(await api.getReport("c1"), report);
  assert.deepEqual(await api.loadEndpoints(), [
    { id: "e1", name: "local", modelName: "glm", providerName: "p", apiFormat: "openai" },
  ]);
  assert.deepEqual(await api.loadSkills(), []);
  assert.deepEqual(calls.map((call) => call.path), [
    "/api/v1/quality/config",
    "/api/v1/quality/tasks?limit=100&project_id=proj-1",
    "/api/v1/quality/tasks/c1",
    "/api/v1/quality/tasks",
    "/api/v1/quality/tasks/c1/start",
    "/api/v1/quality/tasks/c1/cancel",
    "/api/v1/quality/tasks/c1/report",
    "/api/v1/agentconf/endpoints",
    "/api/v1/ability-package-groups",
  ]);
  assert.equal(calls[3]?.init?.method, "POST");
  assert.equal(calls[4]?.init?.method, "POST");
});

test("数据缺失时返回安全默认值（不存在虚构任务）", async () => {
  const { transport } = recordingTransport([null, {}, null, null, {}, {}, null]);
  const api = createQualityApi(transport);
  assert.deepEqual(await api.getConfig(), { root: "" });
  assert.deepEqual(await api.listTasks(null), []);
  assert.deepEqual(await api.createTask({
    ability: "a", ability_version: "1", skill: "s", model_endpoint: null,
    max_turns: 12, max_tool_calls: 40, auto_start: false,
  }, null), { check_id: "" });
});

test("独立 fetch 传输：baseUrl、content-type、Bearer token 与 JSON body", async () => {
  const seen: { url: string; init: FetchInitLike }[] = [];
  const fetchImpl: FetchLike = async (url, init) => {
    seen.push({ url, init });
    return { ok: true, status: 200, json: async () => ({ check_id: "c9" }) };
  };
  const api = createQualityApi(createFetchTransport({ baseUrl: "http://127.0.0.1:18765/", token: "secret-token", fetchImpl }));
  await api.createTask({
    ability: "a", ability_version: "1", skill: "s", model_endpoint: "e1",
    max_turns: 12, max_tool_calls: 40, auto_start: false,
  }, "p1");
  await api.startTask("c9");
  assert.equal(seen[0]?.url, "http://127.0.0.1:18765/api/v1/quality/tasks");
  assert.equal(seen[0]?.init.method, "POST");
  assert.deepEqual(seen[0]?.init.headers, {
    "content-type": "application/json",
    authorization: "Bearer secret-token",
  });
  assert.equal(typeof seen[0]?.init.body, "string");
  assert.deepEqual(JSON.parse(seen[0]?.init.body ?? "null"), {
    ability: "a", ability_version: "1", skill: "s", model_endpoint: "e1",
    max_turns: 12, max_tool_calls: 40, auto_start: false, project_id: "p1",
  });
  assert.equal(seen[1]?.url, "http://127.0.0.1:18765/api/v1/quality/tasks/c9/start");
  assert.equal(seen[1]?.init.method, "POST");
  assert.equal("body" in (seen[1]?.init ?? {}), false, "无 body 的 POST 不发送 body");
});

test("错误映射：嵌套 detail、字符串 detail、error/message 与兜底状态", () => {
  const nested = parseErrorPayload({ detail: { code: "task_not_found", detail: "质检任务不存在" } }, 404);
  assert.ok(nested instanceof QualityApiError);
  assert.equal(nested.code, "task_not_found");
  assert.equal(nested.detail, "质检任务不存在");
  assert.equal(nested.status, 404);
  assert.equal(errorText(nested), "质检任务不存在");
  assert.equal(errorText({ code: "denied", detail: "无权限" }), "无权限");
  assert.equal(parseErrorPayload("boom", 400).code, "http_400");
  assert.equal(parseErrorPayload("boom", 400).detail, "boom");
  assert.equal(parseErrorPayload({ detail: "plain detail" }, 409).detail, "plain detail");
  assert.equal(parseErrorPayload({ error: "busy", message: "队列忙" }, 429).code, "busy");
  assert.equal(parseErrorPayload({ error: "busy", message: "队列忙" }, 429).detail, "队列忙");
  assert.equal(parseErrorPayload(null, 503, "Service Unavailable").detail, "Service Unavailable");
  assert.equal(parseErrorPayload(null, 500).code, "http_500");
  assert.equal(toQualityApiError(new Error("socket closed")).code, "error");
  assert.equal(toQualityApiError("raw failure").detail, "raw failure");
  const existing = new QualityApiError("x", "y", 400);
  assert.equal(toQualityApiError(existing), existing);
});

test("fetch 错误：非 2xx 解析 JSON detail，网络错误与非法响应分别映射", async () => {
  const failing = (payload: unknown, status: number, statusText = ""): FetchLike => async () => ({
    ok: false, status, statusText, json: async () => payload,
  });
  const apiWith = (fetchImpl: FetchLike) => createQualityApi(createFetchTransport({ fetchImpl }));

  await assert.rejects(
    () => apiWith(failing({ detail: { code: "conflict", detail: "正在运行，无法重复启动" } }, 409)).startTask("c1"),
    (error: unknown) => error instanceof QualityApiError
      && error.code === "conflict" && error.detail === "正在运行，无法重复启动" && error.status === 409,
  );
  await assert.rejects(
    () => apiWith(failing({ message: "bad gateway" }, 502)).getTask("c1"),
    (error: unknown) => error instanceof QualityApiError && error.code === "http_502" && error.detail === "bad gateway",
  );
  await assert.rejects(
    () => apiWith(async () => { throw new Error("ECONNREFUSED"); }).getConfig(),
    (error: unknown) => error instanceof QualityApiError && error.code === "network_error" && error.detail === "ECONNREFUSED",
  );
  await assert.rejects(
    () => apiWith(async () => ({ ok: true, status: 200, json: async () => { throw new Error("invalid json"); } })).listTasks(null),
    (error: unknown) => error instanceof QualityApiError && error.code === "invalid_response" && error.status === 200,
  );
});

test("端点目录归一化：忽略无名项并补默认值", () => {
  assert.deepEqual(normalizeEndpoints({ endpoints: [
    { id: "e1", name: "DeepSeek", model_name: "deepseek-chat", provider_name: "ds", api_format: "openai" },
    { id: "e2", name: "Minimal" },
    { id: "e3", name: "" },
    { id: "e4" },
  ] }), [
    { id: "e1", name: "DeepSeek", modelName: "deepseek-chat", providerName: "ds", apiFormat: "openai" },
    { id: "e2", name: "Minimal", modelName: "", providerName: "", apiFormat: "" },
  ]);
  assert.deepEqual(normalizeEndpoints({ endpoints: [] }), []);
  assert.deepEqual(normalizeEndpoints([{ name: "bare", model_name: "m" }]), [
    { id: "bare", name: "bare", modelName: "m", providerName: "", apiFormat: "" },
  ]);
  assert.throws(() => normalizeEndpoints(malformedEndpoints as RawEndpointsPayload), QualityApiError);
});

const groups: RawGroup[] = [
  {
    full_name: "ghrah/ability/quality",
    namespace: "ghrah",
    name: "ability/quality",
    title: "质量检查",
    latest_version: "1.2.0",
    versions: [
      { version: "1.0.0", origin: "builtin", is_latest: false },
      { version: "1.2.0", origin: "workspace:q", is_latest: true },
    ],
    skills: ["lint", "audit"],
  },
  {
    full_name: "ghrah/ability/empty",
    namespace: "ghrah",
    name: "ability/empty",
    latest_version: "2.0.0",
    versions: [{ version: "2.0.0", origin: "builtin", is_latest: true }],
    skills: [],
  },
  {
    full_name: "ns/ability/custom",
    namespace: "custom",
    name: "ability/custom",
    title: "Custom",
    versions: [
      { version: "0.9.0", origin: "builtin", is_latest: false },
      { version: "0.10.0", origin: "builtin", is_latest: true },
    ],
    skills: ["probe"],
  },
  {
    name: "bare",
    versions: [{ version: "3.0.0", origin: "builtin", is_latest: false }],
  },
];

test("能力包目录归一化：按原 pickVersion 规则展开 skill，空技能包被过滤", () => {
  assert.equal(pickVersion(groups[0] as RawGroup), "1.2.0");
  assert.equal(pickVersion(groups[2] as RawGroup), "0.10.0");
  assert.equal(pickVersion({ name: "x", versions: [{ version: "1.0.0" }, { version: "2.0.0" }] }), "2.0.0");
  const skills = normalizeSkills({ groups });
  assert.deepEqual(skills.map((item) => [item.identity, item.ability, item.version, item.skill, item.origin]), [
    ["ghrah.ability/quality", "ghrah/ability/quality", "1.2.0", "lint", "workspace:q"],
    ["ghrah.ability/quality", "ghrah/ability/quality", "1.2.0", "audit", "workspace:q"],
    ["custom.ability/custom", "ns/ability/custom", "0.10.0", "probe", "builtin"],
  ]);
  // 空技能包与缺 skills 的包都不会被展开成选项。
  assert.equal(skills.length, 3);
  const bare = normalizeSkills([{ full_name: "ghrah/ability/bare", versions: [{ version: "3.0.0" }], skills: ["run"] }]);
  assert.deepEqual(bare, [{
    ability: "ghrah/ability/bare",
    identity: "ghrah/ability/bare",
    version: "3.0.0",
    title: "ghrah/ability/bare",
    skill: "run",
    origin: "",
  }]);
  assert.throws(() => normalizeSkills(malformedGroups as RawGroupsPayload), QualityApiError);
});
