import type { ObserverHost } from "@ghrah/observer-web/host";
import assert from "node:assert/strict";
import test from "node:test";
import { decodeDraft, readDraft, writeDraft } from "../../src/composer/draft.ts";

test("按字段恢复旧草稿与请求编号", () => {
  assert.deepEqual(decodeDraft({ text: "草稿", attempt: { id: "one", text: "草稿" } }), {
    text: "草稿", attempt: { id: "one", text: "草稿" },
  });
  assert.deepEqual(decodeDraft({ text: "草稿", attempt: { id: 99, text: "草稿" } }), {
    text: "草稿", attempt: null,
  });
});

test("同一内容的草稿及请求回执跨挂载保留，新内容和新桌面不能取回旧值", () => {
  const host = { contentId: "first" } as ObserverHost;
  const other = { contentId: "second" } as ObserverHost;
  const saved = JSON.stringify({ text: "甲", attempt: { id: "one", text: "甲" } });
  writeDraft(host, "room", saved);
  assert.equal(readDraft(other, "room"), null);
  writeDraft(other, "room", "乙");
  assert.equal(readDraft(host, "room"), saved);
  assert.equal(readDraft(host, "another"), null);
  assert.equal(readDraft({ ...host }, "room"), null);
});
