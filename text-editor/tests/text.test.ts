import assert from "node:assert/strict";
import test from "node:test";
import { plainText, serializeText } from "../src/text.ts";

test("编辑保留 UTF-8 BOM 和原换行，未修改时混合换行也逐字保留", () => {
  const raw = "\uFEFF第一行\r\n第二行\n";
  assert.equal(plainText(raw), "第一行\n第二行\n");
  assert.equal(serializeText(raw, plainText(raw)), raw);
  assert.equal(serializeText(raw, "第三行\n"), "\uFEFF第三行\r\n");
  assert.equal(serializeText("", "正文\n"), "正文\n");
});
