// 嵌入皮肤样式契约：页面自身的变量必须落到本页声明或中央主题 token，不能悬空。
import test from "node:test";
import assert from "node:assert/strict";

import { evolutionStyles } from "../src/styles.ts";

const embeddedRoot = /\.evolution-page\.is-embedded\s*\{([^}]*)\}/.exec(evolutionStyles)?.[1] ?? "";

test("嵌入页面根声明引用中央主题 token，并保留明暗回退", () => {
  const aliases = [
    "--color-bg",
    "--color-surface",
    "--color-surface-2",
    "--color-surface-3",
    "--color-border",
    "--color-border-strong",
    "--color-text",
    "--color-text-muted",
    "--color-text-subtle",
    "--color-selected",
    "--color-selected-line",
    "--color-danger",
    "--color-success",
    "--color-warn",
  ];
  assert.notEqual(embeddedRoot, "", "嵌入页面根规则应当存在");
  for (const alias of aliases) {
    assert.ok(
      embeddedRoot.includes(`${alias}: var(--ghrah-ui-`),
      `${alias} 应引用中央主题 token，不能指向未声明的旧宿主变量`,
    );
  }
  for (const token of ["--spacing-2", "--spacing-3", "--spacing-4", "--font-ui-body", "--font-ui-eyebrow"]) {
    assert.ok(embeddedRoot.includes(`${token}: var(--ghrah-ui-`), `${token} 应由中央尺度 token 派生`);
  }
  assert.match(embeddedRoot, /color-scheme:\s*var\(--ghrah-ui-color-scheme,\s*light dark\)/);
});

test("工作台和详情用到的自定义属性均有本页声明或中央主题来源", () => {
  const definitions = new Set(
    [...evolutionStyles.matchAll(/(--[a-zA-Z0-9-]+)\s*:/g)].map((match) => match[1]),
  );
  const references = new Set(
    [...evolutionStyles.matchAll(/var\(\s*(--[a-zA-Z0-9-]+)/g)].map((match) => match[1]),
  );
  const unresolved = [...references].filter(
    (name) => !definitions.has(name) && !name.startsWith("--ghrah-ui-"),
  );
  assert.deepEqual(unresolved, [], "存在未声明的自定义属性，浏览器会使相关样式失效");
});
