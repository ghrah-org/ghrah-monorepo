import assert from "node:assert/strict";
import test from "node:test";
import { decodeDraft } from "../../src/composer/draft.ts";

test("按字段恢复旧草稿与请求编号", () => {
  assert.deepEqual(decodeDraft({ text: "草稿", attempt: { id: "one", text: "草稿" } }), {
    text: "草稿", attempt: { id: "one", text: "草稿" },
  });
  assert.deepEqual(decodeDraft({ text: "草稿", attempt: { id: 99, text: "草稿" } }), {
    text: "草稿", attempt: null,
  });
});
