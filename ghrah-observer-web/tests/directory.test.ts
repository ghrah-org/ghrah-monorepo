import { readFileSync } from "node:fs";
import assert from "node:assert/strict";
import test from "node:test";
import { decodeDirectory } from "../src/directory.ts";

const node = { id: "room.default", owner: "instance", slot: "main", module: "/components/room/room.js" };

test("接纳已登记的同源构件目录", () => {
  assert.deepEqual(decodeDirectory(JSON.stringify({ schema: 1, nodes: [node] })), {
    status: "ready", schema: 1, nodes: [node],
  });
  assert.deepEqual(decodeDirectory('{"schema":1,"nodes":[]}'), { status: "ready", schema: 1, nodes: [] });
});

test("区分目录版本与损坏数据，拒绝其他地址的模块", () => {
  assert.deepEqual(decodeDirectory('{"schema":3,"nodes":[]}'), { status: "unsupported" });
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

const sample = JSON.parse(readFileSync(new URL("../../contracts/observer/directory-v2.json", import.meta.url), "utf8"));
const read = (nodes: unknown[], schema = 2) => decodeDirectory(JSON.stringify({ ...sample, schema, nodes }));
const [root, child] = sample.nodes;

test("旧目录仅投影已声明字段，扩展发布身份不能进入挂载键", () => {
  const directory = read([{ ...root, extension: 1 }, { ...child, parent: { ...child.parent, publication: "fake" } }], 1);
  assert.equal(directory.status, "ready");
  assert.deepEqual(directory.nodes[0], { id: root.id, owner: root.owner, slot: root.slot, module: root.module });
  assert.deepEqual(directory.nodes[1]?.parent, child.parent);
  assert.ok(Object.isFrozen(directory.nodes) && Object.isFrozen(directory.nodes[1]?.parent));
});

test("发布目录冻结整个快照，拒绝不明扩展、身份错配与不安全修订", () => {
  const result = read(sample.nodes);
  assert.deepEqual(result, { status: "ready", ...sample });
  assert.ok(result.status === "ready" && [result, result.nodes, ...result.nodes].every(Object.isFrozen));
  for (const invalid of [{ epoch: "x" }, { revision: -1 }, { revision: true }, { revision: 2 ** 53 }, { extra: null }]) {
    assert.equal(decodeDirectory(JSON.stringify({ ...sample, ...invalid })).status, "invalid");
  }
  for (const change of [{ publication: root.publication }, { publication: "fake" },
    { component: "other" }, { component: root.component, module: root.module }, { extra: null },
    { parent: { ...child.parent, extra: null } }]) {
    assert.equal(read([root, { ...child, ...change }]).status, "invalid");
  }
});

test("两种目录都拒绝重复槽、根槽错误、父链环、错误域与非法地址", () => {
  const rival = { ...child, id: "other", component: "other", publication: "3".repeat(32), module: "/components/other/demo.js" };
  for (const schema of [1, 2]) {
    for (const nodes of [[root, child, rival], [{ ...root, slot: "wrong" }],
      [root, { ...child, slot: "" }], [root, { ...child, module: "/components/composer/%2e.js" }],
      [root, { ...child, parent: { ...child.parent, owner: "other" } }],
      [child, { ...root, parent: { id: child.id, owner: child.owner } }]]) {
      assert.equal(read(nodes, schema).status, "invalid");
    }
  }
});
