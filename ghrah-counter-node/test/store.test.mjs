import assert from "node:assert/strict";
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import { CounterStore } from "../src/store.mjs";

function fixture(testContext) {
  const directory = mkdtempSync(join(tmpdir(), "ghrah-node-counter-store-"));
  testContext.after(() => rmSync(directory, { recursive: true, force: true }));
  return { directory, file: join(directory, "counter.json") };
}

test("只允许一个写者，关闭后能接管并读取已提交的值", (t) => {
  const { directory, file } = fixture(t);
  const first = new CounterStore(directory);
  t.after(() => first.close());
  assert.equal(first.read(), 0);
  assert.throws(() => new CounterStore(directory), { code: "COUNTER_LOCKED" });
  assert.equal(first.increment(), 1);
  assert.deepEqual(JSON.parse(readFileSync(file, "utf8")), { schema: 1, value: 1 });
  first.close();
  const later = new CounterStore(directory);
  t.after(() => later.close());
  assert.throws(() => first.increment(), { code: "COUNTER_CLOSED", effect: "NO_EFFECT" });
  assert.equal(later.read(), 1);
});

test("拒绝损坏值、非整数字面量和会被舍入的值；失败不占有锁", (t) => {
  const { directory, file } = fixture(t);
  const rejected = [
    "damaged", '{"schema":1,"value":1.0}', '{"schema":1,"value":9007199254740991.1}',
    '{"schema":1,"value":9007199254740992}', '{"schema":1,"value":-1}',
  ];
  for (const text of rejected) {
    writeFileSync(file, text);
    assert.throws(() => new CounterStore(directory));
    assert.equal(readFileSync(file, "utf8"), text);
  }
  writeFileSync(file, '{"schema":1,"value":9007199254740991}');
  const store = new CounterStore(directory);
  t.after(() => store.close());
  assert.throws(() => store.increment(), { code: "COUNTER_LIMIT", effect: "NO_EFFECT" });
  assert.equal(store.read(), Number.MAX_SAFE_INTEGER);
});
