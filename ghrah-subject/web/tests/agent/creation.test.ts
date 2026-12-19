import assert from "node:assert/strict";
import test from "node:test";
import { effectScope } from "vue";
import { createdAgent, managementApi } from "../../src/api.ts";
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
