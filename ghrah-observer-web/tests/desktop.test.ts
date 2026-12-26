import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { accepts, activeNodes } from "../src/desktop/protocol.ts";
import { decodeTopology, encodeCommand, type Operation } from "../src/desktop/topology.ts";

const sample = JSON.parse(readFileSync(new URL("../../contracts/observer/desktop-v1.json", import.meta.url), "utf8"));
const decode = (input: unknown) => decodeTopology(JSON.stringify(input));
const [app] = sample.apps;
const [root, child] = sample.directory.nodes;

test("仅挂载已启动应用的整棵子树，关窗不卸载，退出后移除", () => {
  assert.deepEqual(activeNodes(decode(sample)!), [root, child]);
  assert.deepEqual(activeNodes(decode({ ...sample, surfaces: sample.surfaces.slice(1), slots: [] })!), [root, child]);
  assert.deepEqual(activeNodes(decode({ ...sample, apps: [], surfaces: [], slots: [] })!), []);
});

test("拒绝损坏目录、非根应用、重复身份、错误修订和回执", () => {
  for (const apps of [[app, app], [{ ...app, entry: child.publication }],
    [{ ...app, window: app.id }], [{ ...app, window: "" }], [{ ...app, entry: "absent" }]]) {
    assert.equal(decode({ ...sample, apps }), null);
  }
  for (const nodes of [[child], [root, { ...child, publication: root.publication }],
    [{ ...root, module: "/shell/app.js" }]]) {
    assert.equal(decode({ ...sample, directory: { schema: 1, nodes } }), null);
  }
  for (const invalid of [{ catalog: -1 }, { revision: true }, { schema: 2 }, { receipt: {} }]) {
    assert.equal(decode({ ...sample, ...invalid }), null);
  }
});

test("拒绝未声明字段、伪造的组件名和无法识别的错误代码", () => {
  for (const extra of [
    { secret: "extra" }, { apps: [{ ...app, status: "open" }] },
    { directory: { schema: 1, nodes: [{ ...root, component: "other" }] } },
    { receipt: { request: 1, error: "unknown" } },
  ]) assert.equal(decode({ ...sample, ...extra }), null);
});

test("只接纳同一连接内修订不倒退的快照和当前命令的回执", () => {
  const previous = decode(sample)!;
  assert.equal(accepts(previous, previous, 1), true);
  assert.equal(accepts(previous, previous, 2), false);
  assert.equal(accepts(previous, { ...previous, revision: 0 }, 1), false);
  assert.equal(accepts(previous, { ...previous, catalog: 1 }, 1), false);
  assert.equal(accepts(previous, { ...previous, receipt: undefined }, 1), true);
});

test("旧服务的空号回执不能关联当前命令，同修订的有效更新仍可接收", () => {
  const before = decode(sample)!;
  for (const request of [null, -1, true, 2 ** 53]) {
    assert.equal(decode({ ...sample, receipt: { request, error: "INVALID_COMMAND" } }), null);
  }
  const next = decode({ ...sample, receipt: { request: 0, error: "INVALID_COMMAND" } })!;
  assert.equal(accepts(before, next, 0), true);
  assert.equal(accepts(before, next, 1), false);
  assert.equal(accepts(before, next), false);
});

test("十个命令的共用样例保留完整参数，并绑定本连接的序号和修订", () => {
  const commands: Operation[] = JSON.parse(readFileSync(
    new URL("../../contracts/observer/desktop-commands.json", import.meta.url), "utf8"));
  const names = {
    launch: true, show: true, close: true, exit: true, newWindow: true, newTab: true,
    split: true, move: true, lend: true, return: true,
  } satisfies Record<Operation["action"], true>;
  assert.deepEqual(new Set(commands.map(cmd => cmd.action)), new Set(Object.keys(names)));
  commands.forEach((command, request) => {
    const version = { desktop: sample.desktop, revision: request, catalog: 1 };
    const decoded = JSON.parse(encodeCommand(version, request, command));
    assert.deepEqual(decoded, { ...command, ...version, request });
  });
});

test("应用清单必须精确覆盖已发布的 Web 根，不能绕过许可或混入旧标记", () => {
  const [item] = sample.applications;
  for (const applications of [
    [], [item, item], [{ ...item, entry: child.publication }], [{ ...item, files: "yes" }],
    [{ ...item, tabs: false }], [{ ...item, module: "/shell/app.js" }], [{ ...item, entry: "@preferences" }],
  ]) assert.equal(decode({ ...sample, applications }), null);
  assert.equal(decode({ ...sample, editor: true }), null);
  const { applications, ...legacy } = sample;
  const old = decode({ ...legacy, editor: true })!;
  assert.ok(old.applications.get("@editor")?.files);
  assert.equal(old.applications.get(root.publication)?.files, false);
  assert.equal(decode({ ...legacy, editor: false })?.applications.has("@editor"), false);
});
