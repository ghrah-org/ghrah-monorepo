import assert from "node:assert/strict";
import test from "node:test";
import type { AgentAbility } from "../../src/agent-manager-client.ts";
import {
  abilityCounts, abilityKindLabel, abilityLeaf, abilityMatches, abilityMonogram,
} from "../../src/agent-ability-view.ts";

function ability(member: string, changes: Partial<AgentAbility> = {}): AgentAbility {
  return {
    ref: { package: "ghrah.core", version: "0.4.0", member: `ghrah.core.${member}` },
    description: "说明", kind: "operation", visible: true, bind: false, available: true,
    problem: null, versions: ["0.4.0"], bindings: [], ...changes,
  };
}

test("成员概览区分已授权、未授权、可见与异常", () => {
  const rows = [
    ability("read_file", { bind: true, bindings: ["read_note"] }),
    ability("write_file", { visible: false, problem: "实现缺失", available: false, bind: true }),
    ability("search_files"),
  ];
  assert.deepEqual(abilityCounts(rows), { total: 3, bound: 2, unbound: 1, visible: 2, attention: 1 });
});

test("状态筛选与搜索覆盖完整成员名、说明、调用名和异常原因", () => {
  const bound = ability("read_file", { bind: true, bindings: ["read_note"] });
  const missing = ability("write_file", { problem: "端口未登记", available: false });
  assert.equal(abilityMatches(bound, "bound", ""), true);
  assert.equal(abilityMatches(bound, "unbound", ""), false);
  assert.equal(abilityMatches(missing, "attention", ""), true);
  assert.equal(abilityMatches(bound, "all", "GHRAH.CORE.READ"), true);
  assert.equal(abilityMatches(bound, "all", "read_note"), true);
  assert.equal(abilityMatches(missing, "all", "端口"), true);
  assert.equal(abilityMatches(bound, "all", "不存在"), false);
});

test("成员标题、包标识和类型标签保持稳定", () => {
  assert.equal(abilityLeaf("ghrah.core.read_file"), "read_file");
  assert.equal(abilityLeaf("plain"), "plain");
  assert.equal(abilityMonogram("ghrah.core"), "C");
  assert.equal(abilityMonogram("ghrah.ability-builder"), "A");
  assert.equal(abilityKindLabel("operation"), "工具");
  assert.equal(abilityKindLabel("skill"), "技能");
  assert.equal(abilityKindLabel("mcp"), "MCP");
});
