import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import { templateStyles } from "../../src/template-styles.ts";
import { agentCreationStyles } from "../../src/agent-creation-styles.ts";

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

test("创建实例页样式仅作用于自身，不再用旧 fieldset 后代规则挤压成员组", async () => {
  const layout = await source("styles.ts");
  assert.doesNotMatch(layout, /\.project-agent-create[^{]*fieldset/);
  assert.doesNotMatch(layout, /\.project-agent-create\s*>\s*:not\(label\)/);
  assert.doesNotMatch(agentCreationStyles, /\.template-snapshot-(?:group|member)\b/);
  for (const selector of agentCreationStyles.split("}").map((rule) => rule.split("{")[0]?.trim()).filter(Boolean)) {
    if (selector.startsWith("@")) continue;
    assert.match(selector, /\.project-agent-create/, "选择器必须限定在创建实例页内：" + selector);
  }
});

test("创建实例页为每个能力包保留全宽卡片，成员使用主信息与工具名两列布局", () => {
  assert.match(agentCreationStyles, /\.agent-builder-package\s*\{[^}]*display:\s*block;/);
  assert.match(agentCreationStyles, /\.agent-builder-member\s*\{[^}]*grid-template-columns:\s*minmax\(0,\s*1fr\)\s+minmax\(11rem,\s*14rem\);/);
  assert.match(agentCreationStyles, /\.agent-builder-alias\s*\{[^}]*display:\s*grid;/);
  assert.match(agentCreationStyles, /\.agent-builder-footer\s*\{[^}]*justify-content:\s*space-between;/);
});
