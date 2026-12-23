import assert from "node:assert/strict";
import test from "node:test";
import { effectScope } from "vue";
import { createdAgent, managementApi } from "../../src/api.ts";
import { creationFailure, forgetRequest, rememberRequest, requestSlot } from "../../src/creation-request.ts";
import { useCommands } from "../../src/controls.ts";

const input = {
  project_id: "a".repeat(32), template_id: "b".repeat(32), template_revision: 1, name: "作者",
};
const row = { ...input, agent_id: "c".repeat(32), description: "", archived: false, revision: 0 };

test("创建回执须指向原项目和修订，且具有可选中的稳定身份", () => {
  assert.deepEqual(createdAgent(row, input), row);
  assert.equal(createdAgent({ ...row, deletion_state: "deleted" }, input).deletion_state, "deleted");
  for (const patch of [
    { project_id: "e".repeat(32) }, { template_id: undefined }, { template_revision: 2 },
    { agent_id: "bad" }, { archived: 0 }, { revision: false }, { deletion_state: "pending" },
  ]) assert.throws(() => createdAgent({ ...row, ...patch }, input), TypeError);
});

test("连点不重复创建，断开和错误回执保留请求号，成功后的刷新失败单独报告", async () => {
  const requests: string[] = [];
  const first = Promise.withResolvers<unknown>();
  const api = managementApi({
    async request(_path, _method, { body }) {
      requests.push(body.request_id);
      if (requests.length === 1) return first.promise;
      if (requests.length === 2) return { ...row, template_revision: 2 };
      return row;
    },
  });
  const scope = effectScope();
  let refreshes = 0;
  const command = scope.run(() => useCommands(api, async () => {
    refreshes++;
    throw new Error("断开");
  }))!;
  const selected: string[] = [];
  const run = () => command.run("project-agent-create", input, (result) => {
    selected.push(createdAgent(result, input).agent_id);
  }, true);
  try {
    const pending = run();
    await run();
    assert.equal(requests.length, 1);
    first.reject(new Error("断开"));
    await pending;
    await run();
    assert.deepEqual(selected, []);
    assert.equal(refreshes, 0);
    await run();
    assert.ok(requests[0]);
    assert.deepEqual(requests, Array(3).fill(requests[0]));
    assert.deepEqual(selected, [row.agent_id]);
    assert.equal(refreshes, 1);
    assert.match(command.error.value, /已登记.*刷新失败/);
    await run();
    assert.notEqual(requests.at(-1), requests[0]);
  } finally {
    scope.stop();
  }
});

test("未决请求只在用户明确重试时提交，明确拒绝后显示业务原因", async () => {
  const requests: string[] = [];
  const api = managementApi({
    async request(_path, _method, { body }) {
      requests.push(body.request_id);
      if (requests.length === 1) throw Object.assign(new Error("创建查证未获许可"), {
        code: "CREATION_PENDING", effect: "PROVIDER_REPORTED_NO_EFFECT",
      });
      throw Object.assign(new Error("拒绝"), {
        code: "ABILITY_UNAVAILABLE", effect: "PROVIDER_REPORTED_EFFECT",
      });
    },
  });
  const scope = effectScope();
  const command = scope.run(() => useCommands(api, async () => assert.fail("不应自动刷新")))!;
  try {
    await command.run("project-agent-create", input, undefined, true);
    assert.match(command.error.value, /待确认.*未获许可/);
    assert.equal(requests.length, 1);
    await command.retryCreation.value!();
    assert.deepEqual(requests, [requests[0], requests[0]]);
    assert.equal(command.retryCreation.value, null);
    assert.match(command.error.value, /拒绝.*能力已不可用/);
  } finally {
    scope.stop();
  }
});

test("页面重开仅用摘要关联请求号，不保存输入，浏览器拒绝存储时仍能使用内存", async (t) => {
  const saved = new Map<string, string>();
  const original = Object.getOwnPropertyDescriptor(globalThis, "sessionStorage");
  t.after(() => {
    if (original) Object.defineProperty(globalThis, "sessionStorage", original);
    else Reflect.deleteProperty(globalThis, "sessionStorage");
  });
  Object.defineProperty(globalThis, "sessionStorage", { configurable: true, value: {
    getItem: (k: string) => saved.get(k), setItem: (k: string, id: string) => saved.set(k, id),
    removeItem: (k: string) => saved.delete(k),
  } });
  const key = await requestSlot(JSON.stringify(input));
  const first = rememberRequest(key);
  assert.equal(rememberRequest(key), first);
  assert.notEqual(rememberRequest(await requestSlot(JSON.stringify({ ...input, name: "不同" }))), first);
  assert.doesNotMatch(JSON.stringify([...saved]), /作者|不同|template_id/);
  forgetRequest(key);
  assert.notEqual(rememberRequest(key), first);
  Object.defineProperty(globalThis, "sessionStorage", { get: () => { throw new Error("禁用"); } });
  assert.equal(rememberRequest(key, first), first);
  forgetRequest(key);
});

test("暂停受理与等待查证分别提示，暂停不建议重试未受理的操作", () => {
  const paused = creationFailure(Object.assign(new Error("暂停"), { code: "CREATION_PAUSED" }), "");
  assert.equal(paused.pending, false);
  assert.match(paused.message, /未受理/);
  const pending = creationFailure(Object.assign(new Error("创建派发已暂停"), { code: "CREATION_PENDING" }), "");
  assert.equal(pending.pending, true);
  assert.match(pending.message, /等待|待确认/);
});
