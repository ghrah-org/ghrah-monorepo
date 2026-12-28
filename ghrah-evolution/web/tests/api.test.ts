// 数据访问层单测：锁定 Evolution 路径、Core 能力目录请求、方法与创建请求字段。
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
  assert.equal(ABILITIES_PATH, "/api/core/ability/catalog-groups");
  assert.equal(MODELS_PATH, "/api/agentconf/endpoint-list");
});

test("taskViewPath / taskActionPath 对任务 id 做 URL 编码", () => {
  assert.equal(taskViewPath("evo-1"), "/api/v1/evolution/tasks/evo-1/view");
  assert.equal(taskViewPath("evo/1 x"), "/api/v1/evolution/tasks/evo%2F1%20x/view");
  for (const action of ["start", "retry", "cancel", "adopt", "rollback"] as const) {
    assert.equal(taskActionPath("a b", action), `/api/v1/evolution/tasks/a%20b/${action}`);
  }
});

const sampleAbility = {
  full_name: "ghrah/ability/deploy-guard",
  version: "1.0.0",
  package_root: "D:/ghrah/abilities/deploy-guard/1.0.0",
  package_digest: "sha256:0000000000000000000000000000000000000000000000000000000000000002",
  files: {
    "ability.yaml": "sha256:0000000000000000000000000000000000000000000000000000000000000001",
  },
};

test("创建请求体只包含后端约定的五个字段，ability 透传完整描述且剔除目录附加字段", () => {
  const input = {
    selections: [
      { project_id: "p1", session_id: "s1", ignored: "x" },
      { project_id: "p2", session_id: "s2" },
    ],
    ability: { ...sampleAbility, title: "部署守护", member_count: 2, skill_count: 3, ignored: "x" },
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
    ability: sampleAbility,
    model_endpoint: "glm-5.3",
    task_id: "evo-fixed",
    mode: "full",
  });
  assert.deepEqual(Object.keys(body).sort(), [
    "ability",
    "mode",
    "model_endpoint",
    "selections",
    "task_id",
  ]);
  assert.deepEqual(Object.keys(body.ability!).sort(), [
    "files",
    "full_name",
    "package_digest",
    "package_root",
    "version",
  ]);
  assert.equal(taskCreateBody({ ...input, ability: null } as never).ability, null);
});

test("Evolution 读接口沿用宿主 GET；能力目录 POST Core 并取 groups", async () => {
  const reply = {
    marker: "ok",
    groups: [{ full_name: "ghrah.deploy-guard", versions: [{ version: "1.0.0", origin: "installed" }] }],
  };
  const { host, calls } = mockHost(reply);
  const api = createEvolutionApi(host);
  assert.equal(await api.listTasks(), reply);
  assert.equal(await api.getTaskView("evo-1"), reply);
  assert.equal(await api.listTrajectories(), reply);
  assert.deepEqual(await api.listAbilities(), reply.groups);
  assert.deepEqual(
    calls.map((call) => [call.path, call.method === undefined ? "GET" : call.method, call.options]),
    [
      ["/api/v1/evolution/tasks?limit=100", "GET", undefined],
      ["/api/v1/evolution/tasks/evo-1/view", "GET", undefined],
      ["/api/v1/evolution/catalog/trajectories", "GET", undefined],
      ["/api/core/ability/catalog-groups", "POST", { body: {} }],
    ],
  );
  const empty = mockHost({});
  assert.deepEqual(await createEvolutionApi(empty.host).listAbilities(), []);
});

test("模型目录直接使用 AgentConf endpoint-list 的 LLM 返回并跟随分页", async () => {
  const pages = [
    {
      items: [
        {
          name: "responses-model",
          model_name: "responses-upstream",
          model_type: "llm",
          api_format: "openai.responses",
        },
        {
          name: "chat-a",
          model_name: "chat-a-upstream",
          model_type: "llm",
          api_format: "openai.chat_completions",
        },
      ],
      next_cursor: "next-page",
    },
    {
      items: [
        {
          name: "embedding-model",
          model_name: "embedding-upstream",
          model_type: "embedding",
          api_format: "openai.chat_completions",
        },
        {
          name: "chat-b",
          model_name: "chat-b-upstream",
          model_type: "llm",
          api_format: "openai.chat_completions",
        },
      ],
      next_cursor: null,
    },
  ];
  const calls: Call[] = [];
  const host = {
    request: async (path: string, method?: string, options?: Record<string, unknown>) => {
      calls.push({ path, method, options });
      return pages[calls.length - 1];
    },
  };
  const api = createEvolutionApi(host);
  assert.deepEqual(await api.listModels(), [
    {
      name: "responses-model",
      model_name: "responses-upstream",
      api_format: "openai.responses",
    },
    {
      name: "chat-a",
      model_name: "chat-a-upstream",
      api_format: "openai.chat_completions",
    },
    {
      name: "chat-b",
      model_name: "chat-b-upstream",
      api_format: "openai.chat_completions",
    },
  ]);
  assert.deepEqual(calls, [
    { path: "/api/agentconf/endpoint-list", method: "POST", options: { body: {} } },
    {
      path: "/api/agentconf/endpoint-list",
      method: "POST",
      options: { body: { cursor: "next-page" } },
    },
  ]);
});

test("模型目录拒绝重复分页游标，避免无限请求", async () => {
  let calls = 0;
  const host = {
    request: async () => {
      calls += 1;
      return { items: [], next_cursor: "same-page" };
    },
  };
  await assert.rejects(() => createEvolutionApi(host).listModels(), /分页游标重复/);
  assert.equal(calls, 2);
});

test("createTask POST /tasks，body 由选择摘要生成并规范化 null", async () => {
  const { host, calls } = mockHost({ task_id: "evo-new", status: "created" });
  const api = createEvolutionApi(host);
  const selection = {
    selectedItems: [],
    selectedProjectCount: 1,
    selectedSelections: [{ project_id: "p1", session_id: "s1" }],
    canCreate: true,
    selectedAbility: sampleAbility,
    selectedAbilityName: sampleAbility.full_name,
    endpoint: null,
  };
  const input = createTaskInput(selection, "   ", "ingest");
  assert.equal(input.task_id, null);
  assert.equal(input.model_endpoint, null);
  assert.deepEqual(input.ability, sampleAbility);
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
          ability: sampleAbility,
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
      selectedAbility: { ...sampleAbility, full_name: "ghrah/ability/x" },
      selectedAbilityName: "ghrah/ability/x",
      endpoint: "glm-5.3",
    },
    "",
    "full",
  );
  await assert.rejects(() => api.createTask(input), /HTTP 503/);
  await assert.rejects(() => api.runAction("evo-9", "start"), /HTTP 503/);
});
