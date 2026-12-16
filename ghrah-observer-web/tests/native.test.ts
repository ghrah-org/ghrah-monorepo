import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { decodeTopology, readStructure } from "../src/desktop/topology.ts";

const contracts = new URL("../../contracts/observer/", import.meta.url);
const { entry, structure } = JSON.parse(readFileSync(new URL("native-replay.json", contracts), "utf8"));
const entries = new Set<string>([entry]);
const [main, result] = structure.surfaces;
const [root] = structure.slots;
const read = (patch: object) => readStructure({ ...structure, ...patch }, entries, entries);

test("后端两轮渲染的结构投影保留同一所有者、独立结果窗和零窗实例", () => {
  const tree = read({})!;
  assert.equal(tree.apps.length, 1);
  const [app] = tree.apps;
  assert.equal(app!.native, true);
  assert.deepEqual(app!.contents, []);
  assert.deepEqual(app!.windows, tree.windows);
  assert.deepEqual(tree.windows.map(w => [w.id, w.native, w.single, w.tabs]), [
    [main.id, true, false, []], [result.id, true, false, []],
  ]);
  const empty = read({ slots: [], surfaces: [] })!;
  assert.equal(empty.apps[0]!.native, true);
  assert.deepEqual(empty.windows, []);
});

test("原生窗没有子槽，Web 与原生入口不能混用窗口角色", () => {
  for (const slot of ["tabs", "content", "guest"]) {
    assert.equal(read({ slots: [root, { parent: main.id, slot, children: [] }] }), null);
  }
  assert.equal(read({ slots: [] }), null);
  assert.equal(read({ surfaces: [main, { ...result, role: "window/v1" }] }), null);
  assert.equal(readStructure(structure, entries, new Set()), null);
  assert.equal(readStructure(structure, entries, entries, [], entries), null);
});

test("旧协议不接纳原生顶层，即使入口是合法的已登记 Web 组件", () => {
  for (const schema of [2, 3] as const) {
    const sample = JSON.parse(readFileSync(new URL("desktop-v" + schema + ".json", contracts), "utf8"));
    assert.ok(decodeTopology(JSON.stringify(sample), schema));
    sample.surfaces[0].role = "native-window/v1";
    assert.equal(decodeTopology(JSON.stringify(sample), schema), null);
  }
});
