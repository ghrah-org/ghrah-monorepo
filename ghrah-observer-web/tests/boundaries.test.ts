import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import test from "node:test";
import ts from "typescript";

const root = new URL("../../", import.meta.url);
const text = (path: string) => readFileSync(new URL(path, root), "utf8");

test("目录和桌面协议可在没有 DOM、网络和 Vue 的类型环境中独立检查", () => {
  const sources = ["directory.ts", "desktop/protocol.ts", "desktop/applications.ts", "desktop/native.ts", "desktop/topology.ts"]
    .map(path => fileURLToPath(new URL("../src/" + path, import.meta.url)));
  const program = ts.createProgram(sources, {
    noEmit: true, strict: true, noUncheckedIndexedAccess: true, types: [],
    lib: ["lib.es2022.d.ts"], target: ts.ScriptTarget.ES2022,
    module: ts.ModuleKind.ESNext, moduleResolution: ts.ModuleResolutionKind.Bundler,
    allowImportingTsExtensions: true,
  });
  const errors = ts.getPreEmitDiagnostics(program).map(d => ts.flattenDiagnosticMessageText(d.messageText, "\n"));
  assert.deepEqual(errors, []);
  assert.deepEqual(program.getSourceFiles().filter(file => !program.isSourceFileDefaultLibrary(file))
    .map(file => file.fileName).sort(), sources.sort());
});

test("构件只从公共入口引用宿主类型，壳和构件使用同一 Vue 模块", () => {
  const shell = JSON.parse(text("ghrah-observer-web/package.json"));
  assert.deepEqual(shell.exports, { "./host": { types: "./src/host-contract.ts" } });
  for (const pkg of ["ghrah-observer-web", "ghrah-agentconf-client/web", "ghrah-core/web", "ghrah-subject/web"]) {
    const manifest = JSON.parse(text(pkg + "/package.json"));
    assert.equal(manifest.dependencies?.vue ?? manifest.devDependencies.vue, shell.dependencies.vue);
    assert.match(manifest.scripts.build, /--alias:vue=\/shell\/vue\.js --external:\/shell\/vue\.js/);
    if (pkg === "ghrah-observer-web") continue;
    const base = pkg + "/src/";
    let imported = false;
    for (const file of readdirSync(new URL(base, root), { recursive: true, encoding: "utf8" })) {
      if (!file.endsWith(".ts")) continue;
      const source = ts.createSourceFile(file, text(base + file), ts.ScriptTarget.Latest);
      for (const statement of source.statements) {
        if (!ts.isImportDeclaration(statement) || !ts.isStringLiteral(statement.moduleSpecifier)) continue;
        const name = statement.moduleSpecifier.text;
        if (!name.includes("observer-web")) continue;
        assert.equal(name, "@ghrah/observer-web/host", file);
        assert.ok(statement.importClause?.isTypeOnly, file);
        imported = true;
      }
    }
    assert.ok(imported, pkg);
  }
});

test("宿主归档只含公开类型，不能把壳的运行依赖带给构件", () => {
  const pkg = JSON.parse(text("ghrah-observer-web/host/package.json"));
  const shell = JSON.parse(text("ghrah-observer-web/package.json"));
  assert.equal(pkg.name, shell.name);
  assert.deepEqual(pkg.exports, { "./host": { types: "./host-contract.d.ts" } });
  for (const key of ["dependencies", "peerDependencies", "scripts", "main"]) {
    assert.equal(key in pkg, false, key);
  }
  const source = ts.createSourceFile("host-contract.ts",
    text("ghrah-observer-web/src/host-contract.ts"), ts.ScriptTarget.Latest);
  for (const item of source.statements) {
    assert.ok(ts.isInterfaceDeclaration(item) || ts.isTypeAliasDeclaration(item), item.getText(source));
  }
});
