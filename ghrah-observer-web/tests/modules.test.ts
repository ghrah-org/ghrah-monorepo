import assert from "node:assert/strict";
import test from "node:test";
import { moduleCache } from "../src/modules.ts";

test("同一制品只加载一次，旧请求晚到不能覆盖撤回后重新加载的代码", async () => {
  const old = Promise.withResolvers<{ default: object }>();
  const current = { name: "current" };
  let loads = 0;
  const cache = moduleCache(async () => ++loads === 1 ? old.promise : { default: current });
  cache.retain(["a", "a"]);
  cache.retain(["a"]);
  assert.equal(loads, 1);
  cache.retain([]);
  cache.retain(["a"]);
  await Promise.resolve();
  old.resolve({ default: {} });
  await old.promise;
  await Promise.resolve();
  assert.equal(loads, 2);
  assert.deepEqual(cache.get("a"), { status: "loaded", component: current });
});

test("只允许重试仍然在用的失败模块", async () => {
  const seen: string[] = [];
  const cache = moduleCache(async url => {
    seen.push(url);
    if (!url.includes("?")) throw Error();
    return { default: {} };
  });
  cache.retain(["a", "b"]);
  await Promise.resolve();
  cache.retain(["a"]);
  cache.retry("b");
  cache.retry("a");
  cache.retry("a");
  await Promise.resolve();
  assert.deepEqual(seen, ["a", "b", "a?retry=1"]);
  assert.equal(cache.get("a")?.status, "loaded");
});

test("合并换代时复用已加载代码，迟到的原发布重试不能覆盖新发布", async () => {
  const pending = Promise.withResolvers<{ default: object }>();
  const calls: string[] = [];
  const cache = moduleCache(async url => {
    calls.push(url);
    if (url === "pending") return pending.promise;
    return { default: { name: url } };
  });
  cache.retain(["loaded", "pending"]);
  await Promise.resolve();
  cache.retain(["loaded", "pending"], new Set(["loaded", "pending"]));
  await Promise.resolve();
  pending.resolve({ default: { name: "old" } });
  await pending.promise;
  await Promise.resolve();
  assert.deepEqual(calls, ["loaded", "pending", "pending?retry=1"]);
  assert.deepEqual(cache.get("pending"), { status: "loaded", component: { name: "pending?retry=1" } });
});
