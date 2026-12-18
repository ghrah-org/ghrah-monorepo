import type { AgentAbility } from "./agent-manager-client.ts";
import type { OptionMember, OptionVersion, TemplatePackageOptions } from "./template-client.ts";

/** 取某个能力包当前已安装的版本集合。 */
export function installedPackageVersions(items: AgentAbility[], packageName: string): Set<string> {
  return new Set(items.filter((item) => item.ref.package === packageName).map((item) => item.ref.version));
}

/** 取一个版本中尚未进入成员池的目录成员。 */
export function unaddedVersionMembers(items: AgentAbility[], version: OptionVersion): OptionMember[] {
  const installed = new Set(items.map((item) => item.ref.member));
  return [...version.operations, ...version.skills].filter((member) => !installed.has(member.member));
}

/**
 * 添加成员时允许挑选的版本：新包可选全部可用版本；
 * 已安装的包只允许当前已安装版本，避免同一实例出现同包的第二个版本。
 */
export function addablePackageVersions(
  items: AgentAbility[], pkg: TemplatePackageOptions,
): OptionVersion[] {
  const installed = installedPackageVersions(items, pkg.full_name);
  return pkg.versions.filter((version) =>
    version.selectable && unaddedVersionMembers(items, version).length > 0
    && (installed.size === 0 || installed.has(version.key)));
}

/** 整包切换目标版本：只允许当前实例尚未安装的可用版本。 */
export function switchablePackageVersions(
  items: AgentAbility[], pkg: TemplatePackageOptions,
): OptionVersion[] {
  const installed = installedPackageVersions(items, pkg.full_name);
  return pkg.versions.filter((version) => version.selectable && !installed.has(version.key));
}

/** 把一个目录成员加入成员池；新成员可见，但不自动绑定或授权。 */
export function newPoolMember(
  pkg: TemplatePackageOptions, version: OptionVersion, member: OptionMember,
): AgentAbility {
  return {
    ref: { package: pkg.full_name, version: version.key, member: member.member },
    description: member.description, kind: member.type, visible: true, bind: false,
    available: true, problem: null, versions: pkg.versions.map((row) => row.key), bindings: [],
  };
}

/** 整包添加（或补全已安装版本）：只追加尚未存在的成员，不改动已有成员的授权状态。 */
export function withPackageMembers(
  items: AgentAbility[], pkg: TemplatePackageOptions, version: OptionVersion,
): AgentAbility[] {
  const missing = unaddedVersionMembers(items, version)
    .map((member) => newPoolMember(pkg, version, member));
  return [...items, ...missing];
}

/** 整包移除一个能力包的全部成员；授权与工具绑定随成员一并撤销。 */
export function withoutPackage(items: AgentAbility[], packageName: string): AgentAbility[] {
  return items.filter((item) => item.ref.package !== packageName);
}

/**
 * 整包切换到目标版本：成员集合以目标版本的目录成员为准。
 * 同名成员保留可见、绑定与已授权状态并更新版本；目标新增成员默认可见但不绑定；
 * 目标不再提供的成员从成员池移除，其绑定与授权由实例保存接口一并撤销。
 */
export function withSwitchedPackage(
  items: AgentAbility[], pkg: TemplatePackageOptions, version: OptionVersion,
): AgentAbility[] {
  const existing = new Map(
    items.filter((item) => item.ref.package === pkg.full_name).map((item) => [item.ref.member, item]),
  );
  const members = [...version.operations, ...version.skills];
  const replaced = members.map((member) => {
    const current = existing.get(member.member);
    const added = newPoolMember(pkg, version, member);
    return current
      ? { ...added, description: member.description || current.description, visible: current.visible,
          bind: current.bind, bindings: current.bindings }
      : added;
  });
  const first = items.findIndex((item) => item.ref.package === pkg.full_name);
  if (first < 0) return [...items, ...replaced];
  return [
    ...items.slice(0, first),
    ...replaced,
    ...items.slice(first).filter((item) => item.ref.package !== pkg.full_name),
  ];
}
