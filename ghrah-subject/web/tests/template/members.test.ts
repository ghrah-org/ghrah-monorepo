import assert from "node:assert/strict";
import test from "node:test";
import type { OptionMember, TemplateMember } from "../../src/template-client.ts";
import { distinctMembers, distinctOptionMembers, memberKey } from "../../src/template-client.ts";

function option(key: string, type: OptionMember["type"] = "operation"): OptionMember {
  return { key, member: "ghrah.core." + key, type, description: key + " 说明" };
}

function selected(key: string, version: string | null = null): TemplateMember {
  return {
    namespace: "ghrah", name: "core", member: "ghrah.core." + key,
    type: "operation", version, ability_type: version === null ? "kernel" : "external",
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
