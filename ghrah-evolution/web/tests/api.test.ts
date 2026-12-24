// 数据访问层单测：锁定真实 /api/v1/evolution 路径、方法与创建请求字段。
import test from "node:test";
import assert from "node:assert/strict";

import {
  ABILITIES_PATH,
  EVOLUTION_API,
  MODELS_PATH,
  TASKS_PATH,
  TRAJECTORIES_PATH,
  createEvolutionApi,
  taskActionPath,
  taskCreateBody,
  taskViewPath,
} from "../src/api.ts";
import { createTaskInput } from "../src/model.ts";

interface Call {
  path: string;
  method: string | undefined;
  options: Record<string, unknown> | undefined;
}

function mockHost(reply: unknown = {}) {
  const calls: Call[] = [];
  const host = {
    request: async (path: string, method?: string, options?: Record<string, unknown>) => {
      calls.push({ path, method, options });
      return reply;
    },
  };
  return { host, calls };
}

test("API 基址为真实 evolution 路由，列表固定 limit=100", () => {
  assert.equal(EVOLUTION_API, "/api/v1/evolution");
  assert.equal(TASKS_PATH, "/api/v1/evolution/tasks?limit=100");
  assert.equal(TRAJECTORIES_PATH, "/api/v1/evolution/catalog/trajectories");
  assert.equal(ABILITIES_PATH, "/api/v1/evolution/catalog/abilities");
  assert.equal(MODELS_PATH, "/api/v1/evolution/models");
});

test("taskViewPath / taskActionPath 对任务 id 做 URL 编码", () => {
  assert.equal(taskViewPath("evo-1"), "/api/v1/evolution/tasks/evo-1/view");
  assert.equal(taskViewPath("evo/1 x"), "/api/v1/evolution/tasks/evo%2F1%20x/view");
  for (const action of ["start", "retry", "cancel", "adopt", "rollback"] as const) {
    assert.equal(taskActionPath("a b", action), `/api/v1/evolution/tasks/a%20b/${action}`);
  }
});

test("创建请求体只包含后端约定的五个字段", () => {
  const input = {
    selections: [
      { project_id: "p1", session_id: "s1", ignored: "x" },
      { project_id: "p2", session_id: "s2" },
    ],
    ability_full_name: "ghrah/ability/deploy-guard",
    model_endpoint: "glm-5.3",
    task_id: "evo-fixed",
    mode: "full" as const,
  };
  const body = taskCreateBody(input as never);
  assert.deepEqual(body, {
    selections: [
      { project_id: "p1", session_id: "s1" },
      { project_id: "p2", session_id: "s2" },
    ],
    ability_full_name: "ghrah/ability/deploy-guard",
    model_endpoint: "glm-5.3",
    task_id: "evo-fixed",
    mode: "full",
  });
  assert.deepEqual(Object.keys(body).sort(), [
    "ability_full_name",
    "mode",
    "model_endpoint",
    "selections",
    "task_id",
  ]);
});

test("读接口均为无 method 的 GET，且直接返回宿主响应", async () => {
  const reply = { marker: "ok" };
  const { host, calls } = mockHost(reply);
  const api = createEvolutionApi(host);
  assert.equal(await api.listTasks(), reply);
  assert.equal(await api.getTaskView("evo-1"), reply);
  assert.equal(await api.listTrajectories(), reply);
  assert.equal(await api.listAbilities(), reply);
  assert.equal(await api.listModels(), reply);
  assert.deepEqual(
    calls.map((call) => call.path),
    [
      "/api/v1/evolution/tasks?limit=100",
      "/api/v1/evolution/tasks/evo-1/view",
      "/api/v1/evolution/catalog/trajectories",
      "/api/v1/evolution/catalog/abilities",
      "/api/v1/evolution/models",
    ],
  );
  for (const call of calls) {
    assert.equal(call.method, undefined);
    assert.equal(call.options, undefined);
  }
});

test("createTask POST /tasks，body 由选择摘要生成并规范化 null", async () => {
  const { host, calls } = mockHost({ task_id: "evo-new", status: "created" });
  const api = createEvolutionApi(host);
  const selection = {
    selectedItems: [],
    selectedProjectCount: 1,
    selectedSelections: [{ project_id: "p1", session_id: "s1" }],
    canCreate: true,
    selectedAbilityName: "ghrah/ability/deploy-guard",
    endpoint: null,
  };
  const input = createTaskInput(selection, "   ", "ingest");
  assert.equal(input.task_id, null);
  assert.equal(input.model_endpoint, null);
  assert.equal(input.ability_full_name, "ghrah/ability/deploy-guard");
  assert.equal(input.mode, "ingest");

  const created = await api.createTask(input);
  assert.deepEqual(created, { task_id: "evo-new", status: "created" });
  assert.deepEqual(calls, [
    {
      path: "/api/v1/evolution/tasks",
      method: "POST",
      options: {
        body: {
          selections: [{ project_id: "p1", session_id: "s1" }],
          ability_full_name: "ghrah/ability/deploy-guard",
          model_endpoint: null,
          task_id: null,
          mode: "ingest",
        },
      },
    },
  ]);
});

test("动作接口 POST 到 /tasks/{id}/{action}，不带 body；null 回包归一为 {}", async () => {
  const { host, calls } = mockHost(null);
  const api = createEvolutionApi(host);
  const actions = ["start", "retry", "cancel", "adopt", "rollback"] as const;
  for (const action of actions) {
    assert.deepEqual(await api.runAction("evo-9", action), {});
  }
  assert.deepEqual(
    calls.map((call) => [call.path, call.method === undefined ? "GET" : call.method, call.options]),
    actions.map((action) => [`/api/v1/evolution/tasks/evo-9/${action}`, "POST", undefined]),
  );
});

test("动作回包原样返回（job/status 供重试分支判断）", async () => {
  const { host, calls } = mockHost({ job: "not_pending", status: "running" });
  const api = createEvolutionApi(host);
  assert.deepEqual(await api.runAction("evo-9", "retry"), { job: "not_pending", status: "running" });
  assert.equal(calls.length, 1);
});

test("宿主请求异常原样向上抛出，由页面转成表单/toast 错误", async () => {
  const host = {
    request: async () => {
      throw new Error("HTTP 503");
    },
  };
  const api = createEvolutionApi(host);
  await assert.rejects(() => api.listTasks(), /HTTP 503/);
  const input = createTaskInput(
    {
      selectedItems: [],
      selectedProjectCount: 1,
      selectedSelections: [{ project_id: "p1", session_id: "s1" }],
      canCreate: true,
      selectedAbilityName: "ghrah/ability/x",
      endpoint: "glm-5.3",
    },
    "",
    "full",
  );
  await assert.rejects(() => api.createTask(input), /HTTP 503/);
  await assert.rejects(() => api.runAction("evo-9", "start"), /HTTP 503/);
});
