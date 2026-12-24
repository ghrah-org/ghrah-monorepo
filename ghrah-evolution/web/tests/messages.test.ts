// 词典单测：中英文键集合一致、占位符可替换、缺键保留键路径。
import test from "node:test";
import assert from "node:assert/strict";

import { createTranslator, hasMessage } from "../src/messages.ts";
import { enMessages } from "../src/messages.en.ts";
import { zhMessages } from "../src/messages.zh.ts";

function flatten(node: unknown, prefix = ""): Record<string, string> {
  const out: Record<string, string> = {};
  if (typeof node === "string") {
    out[prefix] = node;
    return out;
  }
  for (const [key, value] of Object.entries(node as Record<string, unknown>)) {
    Object.assign(out, flatten(value, prefix ? `${prefix}.${key}` : key));
  }
  return out;
}

const zh = flatten(zhMessages);
const en = flatten(enMessages);

test("中英文词典键集合完全一致，且没有空字符串", () => {
  assert.ok(Object.keys(zh).length > 150, `zh keys: ${Object.keys(zh).length}`);
  assert.deepEqual(Object.keys(en).sort(), Object.keys(zh).sort());
  for (const [key, value] of Object.entries(zh)) {
    assert.ok(value.trim().length > 0, `empty zh translation: ${key}`);
    assert.ok(key.startsWith("evolution."), `unexpected prefix: ${key}`);
  }
  for (const [key, value] of Object.entries(en)) {
    assert.ok(value.trim().length > 0, `empty en translation: ${key}`);
  }
});

test("占位符在两种语言中一一对应", () => {
  const placeholders = (value: string) => [...value.matchAll(/\{(\w+)\}/g)].map((match) => match[1]).sort();
  for (const key of Object.keys(zh)) {
    assert.deepEqual(placeholders(en[key] || ""), placeholders(zh[key] || ""), `placeholder mismatch: ${key}`);
  }
});

test("createTranslator：正常替换、缺参保留占位符、缺键返回键路径", () => {
  const tZh = createTranslator("zh-CN");
  const tEn = createTranslator("en");
  const key = "evolution.inspector.retryConfirm";
  assert.ok(hasMessage("zh-CN", key));
  assert.ok(hasMessage("en", key));
  assert.ok(tZh(key, { id: "evo-7" }).includes("evo-7"));
  assert.ok(!tZh(key, { id: "evo-7" }).includes("{id}"));
  assert.ok(tZh(key).includes("{id}"));
  assert.ok(tZh(key, { other: "x" }).includes("{id}"));
  assert.notEqual(tZh(key, { id: "evo-7" }), tEn(key, { id: "evo-7" }));
  assert.equal(tZh("evolution.not.a.key"), "evolution.not.a.key");
  assert.equal(hasMessage("zh-CN", "evolution.not.a.key"), false);
  assert.equal(hasMessage("en", "evolution.not.a.key"), false);
});

test("常用键：状态、筛选、标签页与 toast 文本存在", () => {
  const tZh = createTranslator("zh-CN");
  for (const status of ["created", "queued", "ingesting", "analyzing", "running", "aggregating", "evaluating", "rejected", "failed", "done"]) {
    assert.ok(hasMessage("zh-CN", `evolution.status.${status}`), status);
    assert.ok(hasMessage("en", `evolution.status.${status}`), status);
    assert.notEqual(tZh(`evolution.status.${status}`), `evolution.status.${status}`);
  }
  for (const filter of ["all", "running", "rejected", "done"]) {
    assert.ok(hasMessage("zh-CN", `evolution.sidebar.filters.${filter}`), filter);
    assert.ok(hasMessage("en", `evolution.sidebar.filters.${filter}`), filter);
  }
  for (const tab of ["overview", "ingest", "analysis", "synthesis", "aggregate", "evaluation", "report"]) {
    assert.ok(hasMessage("zh-CN", `evolution.detail.tabs.${tab}`), tab);
    assert.ok(hasMessage("en", `evolution.detail.tabs.${tab}`), tab);
  }
  assert.ok(tZh("evolution.toast.created", { id: "evo-1" }).includes("evo-1"));
});

test("英文翻译确实不是中文原文（抽样）", () => {
  for (const key of [
    "evolution.sidebar.search",
    "evolution.task.noneTitle",
    "evolution.modal.title",
    "evolution.detail.tabs.overview",
    "evolution.detail.raw.title",
  ]) {
    assert.notEqual(en[key], zh[key], key);
    assert.match(en[key] || "", /[A-Za-z]/, key);
  }
});
