import assert from "node:assert/strict";
import test from "node:test";
import type { ObserverHost } from "@ghrah/observer-web/host";
import { assemblyRequest } from "../../src/agent-assembly.ts";
import type { AbilityChoice } from "../../src/template-client.ts";
import { memberKey, templatesApi } from "../../src/template-client.ts";

function choice(member: string, overrides: Partial<AbilityChoice> = {}): AbilityChoice {
  return {
    package: "ghrah.core", version: "0.1.0", member, kind: "operation", description: "说明",
    requirement: null, declarable: true, bindable: true, ...overrides,
  };
}

test("直接装配只发送精确成员引用，不携带旧装配轴或绑定名，并保留目录顺序", () => {
  const conversation = choice("conversation", { declarable: false, bindable: false, requirement: "conversation_model" });
  const endTask = choice("end_task", { bindable: false });
  const branchInfo = choice("branch_info");
  const recall = choice("recall_context", { requirement: "branch_context" });
  const skill = choice("review", { kind: "skill", declarable: false, bindable: false });
  const catalog = [conversation, endTask, branchInfo, recall, skill];
  const chosen = new Set([skill, branchInfo, endTask, conversation].map(memberKey));
  const request = assemblyRequest("研究助手", "检查项目", catalog, chosen);
  assert.deepEqual(request, {
    name: "研究助手",
    description: "检查项目",
    members: [
      { package: "ghrah.core", version: "0.1.0", member: "conversation", type: "operation" },
      { package: "ghrah.core", version: "0.1.0", member: "end_task", type: "operation" },
      { package: "ghrah.core", version: "0.1.0", member: "branch_info", type: "operation" },
      { package: "ghrah.core", version: "0.1.0", member: "review", type: "skill" },
    ],
  });
  for (const member of request.members) {
    assert.deepEqual(Object.keys(member).sort(), ["member", "package", "type", "version"]);
  }
});

test("能力目录经 Subject HTTP 同源入口分页读取", async () => {
  const calls: { path: string; method: string; body: unknown }[] = [];
  const pages = [
    { items: [
      { package: "ghrah.core", version: "0.1.0", member: "branch_info", kind: "operation", description: "分支",
        requirement: null, declarable: true, bindable: true, executable: true },
      { package: "ghrah.core", version: "0.1.0", member: "conversation", kind: "operation", description: "对话",
        requirement: "conversation_model", declarable: false, bindable: false, executable: false },
    ], next_cursor: { package: "ghrah.core", version: "0.1.0", member: "conversation" } },
    { items: [
      { package: "ghrah.core", version: "0.1.0", member: "recall_context", kind: "operation", description: "回忆",
        requirement: "branch_context", declarable: true, bindable: true, executable: true },
    ], next_cursor: null },
  ];
  const host = {
    request: async (path: string, method: string, options: { body: unknown }) => {
      calls.push({ path, method, body: options.body });
      return pages[calls.length - 1];
    },
  } as unknown as ObserverHost;
  const choices = await templatesApi(host).choices(new AbortController().signal);
  assert.deepEqual(calls.map(({ path, method }) => [path, method]), [
    ["/api/subject/project/ability-choices", "POST"],
    ["/api/subject/project/ability-choices", "POST"],
  ]);
  assert.deepEqual(calls.map(({ body }) => body), [
    { cursor: null },
    { cursor: { package: "ghrah.core", version: "0.1.0", member: "conversation" } },
  ]);
  assert.deepEqual(choices.map(({ member, requirement, declarable, bindable }) => [member, requirement, declarable, bindable]), [
    ["branch_info", null, true, true],
    ["conversation", "conversation_model", false, false],
    ["recall_context", "branch_context", true, true],
  ]);
});
