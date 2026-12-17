import assert from "node:assert/strict";
import test from "node:test";
import type { ManagementApi } from "../../src/api.ts";
import { agentManagerApi } from "../../src/agent-manager-client.ts";

test("实例成员池解析嵌套引用并保留版本、可见和绑定状态", async () => {
  const response = {
    items: [{
      ref: { package: "ghrah.core", version: "0.2.0", member: "ghrah.core.describe_tool" },
      description: "读取工具定义", kind: "operation", visible: true, bind: false,
      available: true, versions: ["0.2.0", "0.1.0"], bindings: [],
    }],
    next_cursor: null,
  };
  const api = {
    call: async () => response,
  } as unknown as ManagementApi;
  const result = await agentManagerApi(api).abilities({
    project_id: "project", agent_id: "agent",
  }, null, new AbortController().signal);
  assert.equal(result.items.length, 1);
  assert.deepEqual(result.items[0]?.ref, response.items[0]?.ref);
  assert.equal(result.items[0]?.visible, true);
  assert.equal(result.items[0]?.bind, false);
  assert.deepEqual(result.items[0]?.versions, ["0.2.0", "0.1.0"]);
});
