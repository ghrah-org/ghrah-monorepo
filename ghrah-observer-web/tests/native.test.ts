import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { activeNodes } from "../src/desktop/protocol.ts";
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

const snapshot = JSON.parse(readFileSync(new URL("desktop-native.json", contracts), "utf8"));
const decode = (patch: object) => decodeTopology(JSON.stringify({ ...snapshot, ...patch }));
const [session] = snapshot.sessions;
const [first, second] = session.windows;

test("同一快照投影会话和标题，原生入口不下载 Web 组件", () => {
  const current = decode({})!;
  assert.deepEqual(activeNodes(current), []);
  assert.equal(current.apps[0]!.session!.windows.get(result.id)?.title, "Blender Render");
  assert.equal(current.apps[0]!.session!.windows.get(result.id)?.mapping, 5);
  for (const phase of ["starting", "running", "display_lost", "syncing"]) {
    assert.ok(decode({ surfaces: [], slots: [], sessions: [{ ...session, phase, windows: [] }] }));
  }
  assert.ok(decode({ surfaces: [], slots: [], sessions: [], apps: [], launchFailed: entry }));
});

test("拒绝跨实例、重复或缺失的映射、未声明状态和不一致的入口", () => {
  for (const patch of [
    { native: [] }, { native: [entry, entry] }, { native: ["@preferences"] },
    { sessions: [] }, { sessions: [session, session] }, { launchFailed: entry },
    { sessions: [{ ...session, instance: main.id }] },
    { sessions: [{ ...session, windows: [first] }] },
    { sessions: [{ ...session, phase: "starting" }] },
    { sessions: [{ ...session, phase: "missing" }] },
    { sessions: [{ ...session, exit: "open" }] },
    { sessions: [{ ...session, rawKey: 1 }] },
  ]) assert.equal(decode(patch), null);
  for (const patch of [
    { mapping: 0 }, { mapping: first.mapping }, { mapping: true }, { title: null },
    { surface: main.id }, { surface: entry }, { close: "done" }, { key: 123 },
  ]) assert.equal(decode({ sessions: [{ ...session, windows: [first, { ...second, ...patch }] }] }), null);
});
