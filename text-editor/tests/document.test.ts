// SPDX-License-Identifier: Apache-2.0
import test from "node:test";
import assert from "node:assert/strict";
import { useDocument } from "../src/document.ts";

const original = Object.freeze({ name: "原稿.txt", raw: "\uFEFF甲\r\n乙", writable: true });

for (const mode of ["native", "browser"] as const) {
  test(mode + " 冲突和授权过期保留原文，另存成功才释放旧授权", async () => {
    const released = [];
    const doc = useDocument({
      mode, inputOnly: false, copyOnly: false,
      async open() { return original; },
      async save(current, raw, as) {
        assert.equal(current, original);
        assert.equal(raw, "\uFEFF改\r\n乙");
        if (!as) throw mode === "browser" ? "changed" : "expired";
        return { name: "副本.txt", raw, writable: true };
      },
      release(file) { released.push(file); },
    });
    await doc.execute("open");
    assert.equal(doc.text.value, "甲\n乙");
    doc.text.value = "改\n乙";
    await assert.rejects(doc.execute("save"), error => error === (mode === "browser" ? "changed" : "expired"));
    assert.equal(doc.pending.value, true);
    assert.equal(doc.file.value, original);
    assert.deepEqual(released, []);
    assert.ok(await doc.execute("as"));
    assert.equal(doc.pending.value, false);
    assert.deepEqual(released, [original]);
    const next = doc.file.value;
    doc.dispose();
    assert.deepEqual(released, [original, next]);
  });
}

test("下载副本或取消选择不清除未保存状态", async () => {
  const doc = useDocument({
    mode: "download", inputOnly: true, copyOnly: true,
    async open() { return undefined; },
    async save(current, raw) { assert.equal(raw, "稿件"); return undefined; },
    release() { assert.fail(); },
  });
  doc.text.value = "稿件";
  assert.equal(doc.copy.value, true);
  assert.equal(await doc.execute("open"), false);
  assert.equal(await doc.execute("save"), false);
  assert.equal(doc.dirty.value, true);
});

test("保存中即使正文未变也应推迟切换，晚到的授权必须释放", async () => {
  const result = Promise.withResolvers<typeof original>();
  const released = [];
  const doc = useDocument({
    mode: "native", inputOnly: false, copyOnly: false,
    async open() { assert.fail(); },
    save: () => result.promise,
    release(file) { released.push(file); },
  });
  const saving = doc.execute("save");
  assert.equal(doc.pending.value, true);
  assert.equal(await doc.execute("open"), false);
  doc.dispose();
  result.resolve(original);
  assert.equal(await saving, false);
  assert.deepEqual(released, [original]);
  assert.equal(doc.file.value, undefined);
});
