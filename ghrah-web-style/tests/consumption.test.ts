import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { parse } from "postcss";
import ts from "typescript";

const root = new URL("../../", import.meta.url);
const { tokens } = JSON.parse(readFileSync(new URL("../tokens.json", import.meta.url), "utf8"));
const registered = new Set(Object.keys(tokens).map((name) => `--ghrah-ui-${name}`));
const sharedAliases = /^(--font-ui-|--spacing-\d|--radius-(?:sm|md|lg)$)/;

const subject = "ghrah-subject/web/src/";
const core = "ghrah-core/web/src/";
const agentconf = "ghrah-agentconf-client/web/src/styles.ts";
const templates = subject + "template-styles.ts";
const migrated = [
  "ghrah-observer-web/src/style.css", "ghrah-observer-web/src/desktop/style.css",
  ...["styles.ts", "instance-styles.ts", "room-workspace-styles.ts", "settings-styles.ts", "appearance-styles.ts",
    "agent-action-chain-styles.ts", "composer/composer.ts", "composer/message-input-styles.ts",
    "room/room.ts", "room/project-room-styles.ts", "room/attachment-view.ts",
    "room/card/styles.ts", "room/card/surface-styles.ts"]
    .map((path) => subject + path),
  ...["styles.ts", "shell-styles.ts", "card-styles.ts", "catalog-styles.ts",
    "detail-styles.ts", "import-styles.ts"].map((path) => core + path),
  templates,
  agentconf,
];

function styles(path: string) {
  const input = readFileSync(new URL(path, root), "utf8");
  if (path.endsWith(".css")) return parse(input, { from: path });
  const file = ts.createSourceFile(path, input, ts.ScriptTarget.Latest);
  const sheets: string[] = [];
  for (const statement of file.statements) {
    if (!ts.isVariableStatement(statement)) continue;
    for (const { name, initializer } of statement.declarationList.declarations) {
      if (!initializer || !/styles$|surface$/i.test(name.getText(file))) continue;
      if (ts.isNoSubstitutionTemplateLiteral(initializer)) sheets.push(initializer.text);
      if (ts.isTemplateExpression(initializer)) {
        // 被插入的样式片段在各自定义处检查。
        sheets.push([initializer.head.text, ...initializer.templateSpans.map((span) => span.literal.text)].join(""));
      }
    }
  }
  assert.ok(sheets.length, `未找到样式定义：${path}`);
  return parse(sheets.join("\n"), { from: path });
}

for (const path of migrated) {
  test(`${path} 遵循公共样式变量契约`, () => {
    let tokenCount = 0;
    styles(path).walkDecls(({ prop, value }) => {
      assert.ok(!prop.startsWith("--ghrah-ui-"), `组件不应覆盖公共变量定义：${prop}`);
      const references = [...value.matchAll(/var\(\s*(--ghrah-ui-[\w-]+)/g)];
      for (const [, name] of references) assert.ok(registered.has(name), `未知公共变量：${name}`);
      tokenCount += references.length;
      if (sharedAliases.test(prop)) assert.ok(references.length > 0, `通用变量未接入契约：${prop}`);
      if (path === agentconf || path === templates) assert.doesNotMatch(value, /var\(\s*--settings-/);
    });
    // ActionChain 通过 Project 根的私有别名消费已校验的变量。
    if (!path.endsWith("/agent-action-chain-styles.ts")) assert.ok(tokenCount > 0, "未消费公共变量");
  });
}
