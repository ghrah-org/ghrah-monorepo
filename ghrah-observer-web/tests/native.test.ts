import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { activeNodes } from "../src/desktop/protocol.ts";
import { decodeTopology, readStructure } from "../src/desktop/topology.ts";

const contracts = new URL("../../contracts/observer/", import.meta.url);
const { entry, structure } = JSON.parse(readFileSync(new URL("native-replay.json", contracts), "utf8"));
const loanFixture = JSON.parse(readFileSync(new URL("desktop-loan.json", contracts), "utf8"));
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

test("未配置接纳的原生窗没有可挂载子槽，Web 与原生入口仍不能混用窗口角色", () => {
  for (const slot of ["tabs", "content", "guest"]) {
    assert.equal(read({ slots: [root, { parent: main.id, slot, children: [] }] }), null);
  }
  assert.equal(read({ slots: [] }), null);
  assert.equal(read({ surfaces: [main, { ...result, role: "window/v1" }] }), null);
  assert.equal(readStructure(structure, entries, new Set()), null);
  assert.equal(readStructure(structure, entries, entries, [], entries), null);
});

test("配置接纳入口的原生窗可以接纳一项外借内容", () => {
  const program = "a".repeat(32);
  const nativeLoan = {
    ...loanFixture,
    apps: [loanFixture.apps[0], { ...loanFixture.apps[1], entry: program }],
    surfaces: [
      loanFixture.surfaces[0], loanFixture.surfaces[1],
      { ...loanFixture.surfaces[2], publication: program, role: "native-window/v1" },
    ],
    slots: [loanFixture.slots[0], loanFixture.slots[1], loanFixture.slots[3]],
    programs: [{ publication: program, title: "Blender" }],
    native: [program],
    sessions: [{
      instance: loanFixture.apps[1].id, phase: "running", exit: null,
      windows: [{ surface: loanFixture.surfaces[2].id, mapping: 1, title: "Blender", close: null }],
    }],
    hosts: [program],
  };
  const current = decodeTopology(JSON.stringify(nativeLoan))!;
  assert.deepEqual(current.hosts, [program]);
  assert.equal(current.windows[1]!.native, true);
  assert.deepEqual(current.windows[1]!.guest, loanFixture.loans[0]);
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

test("桌面程序无需虚构 Web 模块，逐窗连接凭据不能复用或越过同步期", () => {
  const program = { publication: entry, title: "Blender" };
  const directory = { schema: 1, nodes: [] };
  const stream = "9".repeat(32);
  const programs = [program];
  const windows = [{ ...first, stream }, second];
  const patch = { directory, programs, applications: [], hosts: [], lenders: [], sessions: [{ ...session, windows }] };
  const tree = decode(patch)!;
  assert.equal(tree.programs[0]!.title, "Blender");
  assert.equal(tree.apps[0]!.session!.windows.get(first.surface)?.stream, stream);
  assert.equal(decode({ ...patch, native: [] }), null);
  assert.equal(decode({ ...patch, programs: [program, program] }), null);
  assert.equal(decode({ ...patch, programs: [{ ...program, path: "/app" }] }), null);
  assert.equal(decode({ ...patch, sessions: [{ ...session, windows, phase: "syncing" }] }), null);
  for (const other of [stream, "bad"]) {
    assert.equal(decode({ ...patch, sessions: [{ ...session, windows: [windows[0], { ...second, stream: other }] }] }), null);
  }
});

test("缩放后的源像素不使用设备像素比，忽略画布外的点击", async () => {
  const { sourcePoint } = await import("../src/desktop/display.ts");
  const rect = { left: 12, top: 30, width: 640, height: 400 };
  assert.deepEqual(sourcePoint(rect, 1280, 800, 332, 230), [640, 400]);
  assert.deepEqual(sourcePoint(rect, 1280, 800, 651.75, 429.75), [1279, 799]);
  for (const [x, y] of [[11, 30], [12, 29], [652, 40], [20, 430]]) {
    assert.equal(sourcePoint(rect, 1280, 800, x!, y!), null);
  }
});
