import { readFileSync } from "node:fs";
import assert from "node:assert/strict";
import test from "node:test";
import { decodeDirectory } from "../src/directory.ts";

const sample = JSON.parse(readFileSync(new URL("../../contracts/observer/directory-v1.json", import.meta.url), "utf8"));
const read = (nodes: unknown[]) => decodeDirectory(JSON.stringify({ ...sample, nodes }));
const [root, child] = sample.nodes;

test("目录要求完整的进程、修订和发布身份，拒绝旧格式与其他版本", () => {
  assert.deepEqual(read([]), { status: "ready", ...sample, nodes: [] });
  assert.deepEqual(decodeDirectory('{"schema":1,"nodes":[]}'), { status: "invalid" });
  assert.deepEqual(decodeDirectory(JSON.stringify({ ...sample, schema: 2 })), { status: "unsupported" });
  assert.deepEqual(decodeDirectory("broken JSON"), { status: "invalid" });
  for (const missing of [{ epoch: undefined }, { revision: undefined }]) {
    assert.equal(decodeDirectory(JSON.stringify({ ...sample, ...missing })).status, "invalid");
  }
  for (const missing of [{ component: undefined }, { publication: undefined }]) {
    assert.equal(read([{ ...root, ...missing }]).status, "invalid");
  }
});

test("子节点可前置，父实例必须存在，模块必须来自同源构件路径", () => {
  assert.equal(read([child, root]).status, "ready");
  assert.equal(read([child]).status, "invalid");
  for (const module of ["https://example.invalid/module.js", "/shell/app.js", "/components/room/../x.js"]) {
    assert.equal(read([{ ...root, module }]).status, "invalid");
  }
});

test("发布目录冻结整个快照，拒绝不明扩展、身份错配与不安全修订", () => {
  const result = read(sample.nodes);
  assert.deepEqual(result, { status: "ready", ...sample });
  assert.ok(result.status === "ready" && [result, result.nodes, ...result.nodes, result.nodes[1]?.parent].every(Object.isFrozen));
  for (const invalid of [{ epoch: "x" }, { revision: -1 }, { revision: true }, { revision: 2 ** 53 }, { extra: null }]) {
    assert.equal(decodeDirectory(JSON.stringify({ ...sample, ...invalid })).status, "invalid");
  }
  for (const change of [{ publication: root.publication }, { publication: "fake" },
    { component: "other" }, { component: root.component, module: root.module }, { extra: null },
    { parent: { ...child.parent, extra: null } }]) {
    assert.equal(read([root, { ...child, ...change }]).status, "invalid");
  }
});

test("拒绝重复槽、根槽错误、父链环、错误域与非法地址", () => {
  const rival = { ...child, id: "other", component: "other", publication: "3".repeat(32), module: "/components/other/demo.js" };
  for (const nodes of [[root, child, rival], [{ ...root, slot: "wrong" }],
    [root, { ...child, slot: "" }], [root, { ...child, module: "/components/composer/%2e.js" }],
    [root, { ...child, parent: { ...child.parent, owner: "other" } }],
    [child, { ...root, parent: { id: child.id, owner: child.owner } }]]) {
    assert.equal(read(nodes).status, "invalid");
  }
});
