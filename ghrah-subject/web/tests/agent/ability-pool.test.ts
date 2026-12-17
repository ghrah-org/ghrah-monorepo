import assert from "node:assert/strict";
import test from "node:test";
import type { AgentAbility } from "../../src/agent-manager-client.ts";
import type { OptionMember, OptionVersion, TemplatePackageOptions } from "../../src/template-client.ts";
import {
  addablePackageVersions, newPoolMember, switchablePackageVersions, unaddedVersionMembers,
  withPackageMembers, withoutPackage, withSwitchedPackage,
} from "../../src/agent-ability-pool.ts";

function member(name: string, type: OptionMember["type"] = "operation"): OptionMember {
  return { key: name, member: "ghrah.core." + name, type, description: name + " 说明" };
}

function version(key: string, members: OptionMember[], selectable = true): OptionVersion {
  return {
    key, label: key, recorded_version: key, is_latest: false, selectable, problem: selectable ? null : "不可用",
    operations: members.filter((item) => item.type !== "skill"), skills: members.filter((item) => item.type === "skill"),
  };
}

function pkg(name: string, versions: OptionVersion[]): TemplatePackageOptions {
  const [namespace, short] = name.split(".");
  return { namespace: namespace ?? "", name: short ?? "", full_name: name, title: name, ability_type: "kernel", versions };
}

function installed(name: string, version: string, memberName: string, flags: Partial<AgentAbility> = {}): AgentAbility {
  const full = name + "." + memberName;
  return {
    ref: { package: name, version, member: full }, description: memberName + " 说明", kind: "operation",
    visible: true, bind: false, available: true, problem: null, versions: [version], bindings: [], ...flags,
  };
}

test("已安装能力包只能继续选择当前版本，并可补充同版本未添加成员", () => {
  const current = installed("ghrah.core", "0.4.0", "bind_member");
  const core = pkg("ghrah.core", [
    version("0.4.0", [member("bind_member"), member("unbind_member")]),
    version("0.3.0", [member("run_script")]),
    version("0.2.0", [member("describe_tool")], false),
  ]);
  assert.deepEqual(addablePackageVersions([current], core).map((row) => row.key), ["0.4.0"]);
  assert.deepEqual(unaddedVersionMembers([current], core.versions[0]!).map((row) => row.key), ["unbind_member"]);
  assert.deepEqual(switchablePackageVersions([current], core).map((row) => row.key), ["0.3.0"]);
});

test("未安装能力包可以添加任一可选版本及整包，不可用版本不进入候选", () => {
  const core = pkg("ghrah.core", [
    version("0.4.0", [member("bind_member"), member("unbind_member")]),
    version("0.3.0", [member("run_script")]),
    version("0.2.0", [member("describe_tool")], false),
  ]);
  assert.deepEqual(addablePackageVersions([], core).map((row) => row.key), ["0.4.0", "0.3.0"]);
  const filled = withPackageMembers([], core, core.versions[1]!);
  assert.deepEqual(filled.map((row) => row.ref), [
    { package: "ghrah.core", version: "0.3.0", member: "ghrah.core.run_script" },
  ]);
  assert.equal(filled[0]?.visible, true);
  assert.equal(filled[0]?.bind, false);
});

test("整包添加只追加缺失成员，不重复也不改动已有成员的授权状态", () => {
  const core = pkg("ghrah.core", [version("0.4.0", [member("bind_member"), member("unbind_member")])]);
  const existing = installed("ghrah.core", "0.4.0", "bind_member", { bind: true, bindings: ["bind_member"] });
  const once = withPackageMembers([existing], core, core.versions[0]!);
  assert.deepEqual(once.map((row) => row.ref.member), ["ghrah.core.bind_member", "ghrah.core.unbind_member"]);
  assert.equal(once[0]?.bind, true);
  assert.equal(once[1]?.bind, false);
  assert.equal(once[1]?.visible, true);
  assert.equal(withPackageMembers(once, core, core.versions[0]!).length, 2);
});

test("新成员构造函数只生成可见未绑定的实例成员", () => {
  const core = pkg("ghrah.core", [version("0.3.0", [member("run_script")])]);
  const added = newPoolMember(core, core.versions[0]!, core.versions[0]!.operations[0]!);
  assert.equal(added.visible, true);
  assert.equal(added.bind, false);
  assert.deepEqual(added.bindings, []);
  assert.equal(added.ref.version, "0.3.0");
});

test("整包移除只移除指定能力包的全部成员", () => {
  const core = installed("ghrah.core", "0.4.0", "bind_member");
  const fs = installed("ghrah.fs", "0.2.0", "read_file");
  assert.deepEqual(withoutPackage([core, fs], "ghrah.core").map((row) => row.ref.package), ["ghrah.fs"]);
});

test("整包切换版本以目标版本成员集合为准，保留同名成员状态并默认不绑定新增成员", () => {
  const core = pkg("ghrah.core", [
    version("0.4.0", [member("bind_member"), member("unbind_member")]),
    version("0.3.0", [member("run_script"), member("bind_member")]),
  ]);
  const fs = installed("ghrah.fs", "0.2.0", "read_file");
  const bind = installed("ghrah.core", "0.4.0", "bind_member", { bind: true, visible: false, bindings: ["old_alias"] });
  const unbind = installed("ghrah.core", "0.4.0", "unbind_member", { bindings: ["to_remove"] });
  const switched = withSwitchedPackage([fs, bind, unbind], core, core.versions[1]!);
  assert.equal(switched[0], fs);
  const targetMembers = switched.filter((row) => row.ref.package === "ghrah.core");
  assert.deepEqual(targetMembers.map((row) => row.ref.member), ["ghrah.core.run_script", "ghrah.core.bind_member"]);
  const kept = targetMembers.find((row) => row.ref.member === "ghrah.core.bind_member");
  assert.deepEqual(kept?.ref, { package: "ghrah.core", version: "0.3.0", member: "ghrah.core.bind_member" });
  assert.equal(kept?.bind, true);
  assert.equal(kept?.visible, false);
  assert.deepEqual(kept?.bindings, ["old_alias"]);
  const added = targetMembers.find((row) => row.ref.member === "ghrah.core.run_script");
  assert.equal(added?.visible, true);
  assert.equal(added?.bind, false);
  assert.deepEqual(added?.bindings, []);
  assert.equal(switched.some((row) => row.ref.member === "ghrah.core.unbind_member"), false);
});
