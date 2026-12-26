import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { accepts, activeNodes } from "../src/desktop/protocol.ts";
import { decodeTopology } from "../src/desktop/topology.ts";

function sample(name: string) {
  return JSON.parse(readFileSync(new URL("../../contracts/observer/" + name + ".json", import.meta.url), "utf8"));
}
const valid = sample("desktop-split");
const decode = (patch: object) => decodeTopology(JSON.stringify({ ...valid, ...patch }));
const [win, first, second, single] = valid.surfaces;
const [main, tabs, content] = valid.slots;

test("与后端共用拆窗结果，窗口和内容分别按槽排序，应用入口保留一份", () => {
  const snapshot = decode({})!;
  assert.deepEqual(activeNodes(snapshot), valid.directory.nodes);
  assert.deepEqual(snapshot.apps[0]!.windows.map(w => [w.id, w.single, w.tabs.map(c => c.id)]), [
    [win.id, false, [first.id]], [single.id, true, [second.id]],
  ]);
  assert.deepEqual(snapshot.apps[0]!.contents[1]!.source, { parent: single.id, slot: "content" });
  const merged = decode({
    revision: 4, surfaces: [win, first, second],
    slots: [{ ...main, children: [win.id] }, { ...tabs, children: [second.id, first.id] }],
  })!;
  assert.deepEqual(merged.apps[0]!.windows[0]!.tabs.map(c => c.number), [2, 1]);
  const parked = decode({ surfaces: [first, second], slots: [] })!;
  assert.deepEqual(parked.apps[0]!.windows, []);
  assert.deepEqual(parked.apps[0]!.contents.map(c => c.source), [null, null]);
});

test("共用无效挂载样例，拒绝未知槽、重复挂载、单项空窗和顶层错位", () => {
  for (const invalid of sample("desktop-invalid-slots")) {
    const slots = [main, tabs, content].map(slot => slot.parent === invalid.parent ? invalid : slot);
    assert.equal(decode({ slots }), null);
  }
  for (const slots of [[main, tabs], [main, tabs, tabs, content], [main, tabs, content, {}]]) {
    assert.equal(decode({ slots }), null);
  }
});

test("拒绝错误发布、身份冲突和未经接纳的跨实例挂载", () => {
  const other = { entry: "@preferences", id: "a".repeat(32) };
  for (const patch of [
    { apps: [...valid.apps, other], surfaces: [win, first, { ...second, owner: other.id,
      publication: other.entry }, single] },
    { apps: [{ ...valid.apps[0], entry: valid.directory.nodes[1].publication }] },
    { apps: [...valid.apps, ...valid.apps] }, { desktop: first.id },
    { surfaces: [...valid.surfaces, first] }, { surfaces: [win, first, second, { ...single, role: "window" }] },
    { surfaces: [win, first, { ...second, owner: other.id }, single] },
    { surfaces: [win, first, { ...second, publication: other.entry }, single] },
    { apps: [{ ...valid.apps[0], window: win.id }] }, { surfaces: null }, { slots: {} },
    { revision: -1 }, { catalog: false }, { receipt: { request: 2, error: "BAD" } },
  ]) assert.equal(decode(patch), null);
});

test("拒绝未知协议和跨桌面回执", () => {
  for (const schema of [0, 2, 3, 4]) assert.equal(decode({ schema }), null);
  const snapshot = decode({})!;
  assert.equal(accepts(snapshot, snapshot, 3), true);
  assert.equal(accepts(snapshot, snapshot, 2), false);
  assert.equal(accepts(snapshot, { ...snapshot, desktop: "9".repeat(32) }, 3), false);
  assert.equal(accepts(snapshot, { ...snapshot, revision: 1 }, 3), false);
});

test("跨实例保持桌面 main 顺序，不能从应用分组或实体创建顺序推断", () => {
  const other = { entry: "@preferences", id: "a".repeat(32) };
  const empty = { ...single, id: "b".repeat(32), publication: other.entry, owner: other.id };
  const settings = { ...first, id: "c".repeat(32), publication: other.entry, owner: other.id };
  const children = [single.id, empty.id, win.id];
  const snapshot = decode({
    apps: [...valid.apps, other],
    surfaces: [...valid.surfaces, empty, settings],
    slots: [{ ...main, children }, tabs, content, { parent: empty.id, slot: "content", children: [settings.id] }],
  })!;
  assert.deepEqual(snapshot.windows.map(w => w.id), children);
  assert.deepEqual(snapshot.apps[0]!.windows.map(w => w.id), [single.id, win.id]);
  assert.equal(snapshot.apps[1]!.windows[0]!.single, true);
});
