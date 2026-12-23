import assert from "node:assert/strict";
import test from "node:test";
import { decodeDirectory } from "../src/directory.ts";

const node = { id: "room.default", owner: "instance", slot: "main", module: "/components/room/room.js" };

test("接纳已登记的同源构件目录", () => {
  assert.deepEqual(decodeDirectory(JSON.stringify({ schema: 1, nodes: [node] })), {
    status: "ready", nodes: [node], contributions: [],
  });
  assert.deepEqual(decodeDirectory('{"schema":1,"nodes":[]}'), {
    status: "ready", nodes: [], contributions: [],
  });
});

const contribution = {
  point: "instance.dock", id: "quality", label: "质检", order: 20, icon: "QualityIcon",
  view: "QualityView", owner: "domain:1", module: "/components/quality/dock-abc.js",
};

test("接纳具名扩展贡献并保留缺省空列表", () => {
  assert.deepEqual(decodeDirectory(JSON.stringify({ schema: 1, nodes: [], contributions: [contribution] })), {
    status: "ready", nodes: [], contributions: [contribution],
  });
});

test("拒绝损坏、重复或可执行地址的扩展贡献", () => {
  const read = (contributions: unknown) =>
    decodeDirectory(JSON.stringify({ schema: 1, nodes: [], contributions })).status;
  assert.equal(read("not-a-list"), "invalid");
  assert.equal(read([{ ...contribution, module: "/components/quality/../dock.js" }]), "invalid");
  assert.equal(read([{ ...contribution, module: "https://example.invalid/dock.js" }]), "invalid");
  assert.equal(read([{ ...contribution, icon: "not-an-export" }]), "invalid");
  assert.equal(read([{ ...contribution, point: "dock" }]), "invalid");
  assert.equal(read([{ ...contribution, label: "  " }]), "invalid");
  assert.equal(read([{ ...contribution, order: 1.5 }]), "invalid");
  assert.equal(read([{ ...contribution, order: true }]), "invalid");
  assert.equal(read([contribution, contribution]), "invalid");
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
