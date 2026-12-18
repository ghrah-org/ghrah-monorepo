import assert from "node:assert/strict";
import test from "node:test";
import type { OptionMember, TemplateMember, TemplatePackageOptions } from "../../src/template-client.ts";
import { distinctMembers, distinctOptionMembers, memberKey } from "../../src/template-client.ts";
import { orderAddedPackages, withNewestPackage } from "../../src/template-abilities.ts";

function option(key: string, type: OptionMember["type"] = "operation"): OptionMember {
  return { key, member: "ghrah.core." + key, type, description: key + " 说明" };
}

function selected(key: string, version = "0.1.0", ability_type: TemplateMember["ability_type"] = "kernel"): TemplateMember {
  return {
    namespace: "ghrah", name: "core", member: "ghrah.core." + key,
    type: "operation", version, ability_type,
  };
}

test("目录中重复回报的同一成员只展示一次，且保留首次出现的位置", () => {
  const rows = distinctOptionMembers([
    option("end_task"), option("describe_tool"), option("describe_tool"), option("load_skill"),
  ]);
  assert.deepEqual(rows.map((row) => row.key), ["end_task", "describe_tool", "load_skill"]);
});

test("整包展开后的重复成员只保留一条显式快照", () => {
  const rows = distinctMembers([
    selected("end_task"), selected("describe_tool"), selected("describe_tool"),
    selected("load_skill"), selected("load_skill"),
  ]);
  assert.deepEqual(rows.map((row) => row.member), [
    "ghrah.core.end_task", "ghrah.core.describe_tool", "ghrah.core.load_skill",
  ]);
  assert.equal(new Set(rows.map(memberKey)).size, rows.length);
});

test("内核成员以真实版本区分，相同成员名的不同版本不会被误去重", () => {
  const rows = distinctMembers([selected("describe_tool", "0.1.0"), selected("describe_tool", "0.2.0")]);
  assert.deepEqual(rows.map((row) => row.version), ["0.1.0", "0.2.0"]);
  assert.equal(new Set(rows.map(memberKey)).size, 2);
});

function packageOption(fullName: string, title: string): TemplatePackageOptions {
  const [namespace, name] = fullName.split(".");
  return { namespace, name, full_name: fullName, title, ability_type: "external", versions: [] };
}

test("新添加的能力包始终置顶，已有包保持相对顺序且不会重复", () => {
  assert.deepEqual(withNewestPackage(["ghrah.fs", "ghrah.shell"], "ghrah.core"), ["ghrah.core", "ghrah.fs", "ghrah.shell"]);
  assert.deepEqual(withNewestPackage(["ghrah.fs", "ghrah.shell"], "ghrah.shell"), ["ghrah.shell", "ghrah.fs"]);
});

test("能力包列表按最近添加顺序展示，而非目录原始顺序，且搜索后仍保持置顶", () => {
  const options = [packageOption("ghrah.fs", "Filesystem"), packageOption("ghrah.shell", "Shell"), packageOption("ghrah.core", "Core")];
  assert.deepEqual(orderAddedPackages(options, ["ghrah.core", "ghrah.fs"], "").map((pkg) => pkg.full_name), ["ghrah.core", "ghrah.fs"]);
  assert.deepEqual(orderAddedPackages(options, ["ghrah.core", "ghrah.fs"], "file").map((pkg) => pkg.full_name), ["ghrah.fs"]);
});
