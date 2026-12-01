import assert from "node:assert/strict";
import test from "node:test";
import { decodeDirectory } from "../src/directory.ts";

const node = { id: "room.default", owner: "instance", slot: "main", module: "/components/room/room.js" };

test("接纳已登记的同源构件目录", () => {
  assert.deepEqual(decodeDirectory(JSON.stringify({ schema: 1, nodes: [node] })), {
    status: "ready", nodes: [node],
  });
  assert.deepEqual(decodeDirectory('{"schema":1,"nodes":[]}'), { status: "ready", nodes: [] });
});

test("区分目录版本与损坏数据，拒绝其他地址的模块", () => {
  assert.deepEqual(decodeDirectory('{"schema":2,"nodes":[]}'), { status: "unsupported" });
  assert.deepEqual(decodeDirectory("broken JSON"), { status: "invalid" });
  for (const module of ["https://example.invalid/module.js", "/shell/app.js", "/components/room/../x.js"]) {
    assert.deepEqual(decodeDirectory(JSON.stringify({ schema: 1, nodes: [{ ...node, module }] })), {
      status: "invalid",
    });
  }
});

test("子节点须指向当前目录中的精确父实例，且父链不能成环", () => {
  const child = {
    ...node,
    id: "room.composer",
    owner: "child",
    module: "/components/room-composer/composer.js",
    slot: "composer",
    parent: { id: node.id, owner: node.owner },
  };
  const read = (nodes: unknown[]) => decodeDirectory(JSON.stringify({ schema: 1, nodes }));
  assert.equal(read([child, node]).status, "ready");
  assert.equal(read([child, { ...node, owner: "replacement" }]).status, "invalid");
  assert.equal(read([child, { ...node, parent: { id: child.id, owner: child.owner } }]).status, "invalid");
});
