import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import { templateStyles } from "../../src/template-styles.ts";

const source = (name: string) => readFile(new URL("../../src/" + name, import.meta.url), "utf8");

test("模板弹窗不复用实例设置弹窗的通用后代样式", async () => {
  assert.doesNotMatch(templateStyles, /\.instance-settings-scrim\b/);
  assert.doesNotMatch(await source("template-editor.ts"), /instance-settings-scrim/);
  assert.doesNotMatch(await source("template-page.ts"), /instance-settings-scrim/);
});

test("模板确认框只排列自己的按钮区，成员组保持单列", () => {
  assert.match(templateStyles, /\.template-confirm > section div\s*\{[^}]*justify-content:\s*flex-end;/);
  assert.match(templateStyles, /\.template-ability-group\s*\{[^}]*display:\s*grid;[^}]*grid-template-columns:\s*minmax\(0,\s*1fr\);/);
});
