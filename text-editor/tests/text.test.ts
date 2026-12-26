import assert from "node:assert/strict";
import test from "node:test";
import { formatLabel, plainText, serializeText } from "../src/text.ts";

test("编辑保留 UTF-8 BOM 和原换行，未修改时混合换行也逐字保留", () => {
  const raw = "\uFEFF第一行\r\n第二行\n";
  assert.equal(plainText(raw), "第一行\n第二行\n");
  assert.equal(serializeText(raw, plainText(raw)), raw);
  assert.equal(serializeText(raw, "第三行\n"), "\uFEFF第三行\r\n");
  assert.equal(serializeText("", "正文\n"), "正文\n");
});

test("格式提示跟随文档的 BOM、换行和修改状态", () => {
  assert.equal(formatLabel("", false), "UTF-8 · LF");
  assert.equal(formatLabel("甲\r乙", false), "UTF-8 · CR");
  assert.equal(formatLabel("\uFEFF甲\r\n乙", true), "UTF-8 BOM · CRLF");
  assert.equal(formatLabel("甲\n乙\r\n", false), "UTF-8 · CR/LF*");
  assert.equal(formatLabel("甲\n乙\r\n", true), "UTF-8 · LF");
});
