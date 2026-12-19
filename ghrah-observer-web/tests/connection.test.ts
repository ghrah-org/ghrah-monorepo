import assert from "node:assert/strict";
import test from "node:test";
import { connection } from "../src/connection.ts";

function fixture() {
  return connection("local", () => {}, () => {});
}

test("首次通知失败只撤掉本次订阅，释放函数仍可用", async t => {
  const log = t.mock.method(console, "error", () => {});
  const { api, report } = fixture();
  let calls = 0;
  const release = api.subscribe(() => { calls++; throw Error("private"); });
  api.subscribe(async () => { calls++; throw Error("private"); });
  await new Promise(resolve => setImmediate(resolve));
  report("connected");
  release();
  assert.equal(calls, 2);
  assert.equal(log.mock.callCount(), 2);
});

test("同步异常和异步拒绝都不阻断其他订阅者，后续可继续通知", async t => {
  const log = t.mock.method(console, "error", () => {});
  const { api, report } = fixture();
  const seen: string[] = [];
  api.subscribe(state => { if (state === "connected") throw Error(); });
  api.subscribe(async state => { if (state === "connected") throw Error(); });
  api.subscribe(state => seen.push(state));
  report("connected");
  report("connected");
  report("disconnected");
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(seen, ["connecting", "connected", "disconnected"]);
  assert.equal(log.mock.callCount(), 2);
});

test("通知中退订、订阅和重入均保持状态顺序", () => {
  const { api, report, status } = fixture();
  const seen: string[] = [];
  let stop = () => {};
  api.subscribe(state => {
    if (state !== "connected") return;
    stop();
    api.subscribe(s => seen.push("new:" + s));
    report("disconnected");
  });
  stop = api.subscribe(state => seen.push("old:" + state));
  api.subscribe(state => seen.push("last:" + state));
  report("connected");
  assert.equal(status.value, "disconnected");
  assert.deepEqual(seen, [
    "old:connecting", "last:connecting", "new:connected", "last:connected",
    "last:disconnected", "new:disconnected",
  ]);
});
