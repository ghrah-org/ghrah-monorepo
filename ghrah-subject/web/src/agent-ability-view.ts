import type { AgentAbility } from "./agent-manager-client.ts";

export type AbilityFilter = "all" | "bound" | "unbound" | "attention";

export const abilityFilters: readonly { key: AbilityFilter; label: string }[] = [
  { key: "all", label: "全部" },
  { key: "bound", label: "已授权" },
  { key: "unbound", label: "未授权" },
  { key: "attention", label: "不可用" },
];

export interface AbilityCounts {
  total: number;
  bound: number;
  unbound: number;
  visible: number;
  attention: number;
}

/** 统计实例成员池的授权、可见性与实现异常数量。 */
export function abilityCounts(items: AgentAbility[]): AbilityCounts {
  const bound = items.filter((item) => item.bind).length;
  return {
    total: items.length,
    bound,
    unbound: items.length - bound,
    visible: items.filter((item) => item.visible).length,
    attention: items.filter((item) => item.problem !== null).length,
  };
}

/** 判断成员是否命中当前状态筛选与关键词。 */
export function abilityMatches(item: AgentAbility, filter: AbilityFilter, rawQuery: string): boolean {
  const matchesFilter = filter === "all"
    || (filter === "bound" && item.bind)
    || (filter === "unbound" && !item.bind)
    || (filter === "attention" && item.problem !== null);
  if (!matchesFilter) return false;
  const query = rawQuery.trim().toLocaleLowerCase();
  if (!query) return true;
  return [
    item.ref.package, item.ref.member, item.ref.version, item.description, item.problem ?? "",
    ...item.bindings,
  ].some((value) => value.toLocaleLowerCase().includes(query));
}

/** 取成员名的末段作为列表中的短标题，完整名称仍单独展示。 */
export function abilityLeaf(member: string): string {
  const index = member.lastIndexOf(".");
  return index >= 0 && index < member.length - 1 ? member.slice(index + 1) : member;
}

/** 取能力包名末段的首字母作为轻量包标识。 */
export function abilityMonogram(packageName: string): string {
  const leaf = packageName.slice(packageName.lastIndexOf(".") + 1);
  return (leaf[0] ?? packageName[0] ?? "•").toLocaleUpperCase();
}

/** 返回界面统一使用的成员类型名称。 */
export function abilityKindLabel(kind: AgentAbility["kind"]): string {
  return kind === "skill" ? "技能" : kind === "mcp" ? "MCP" : "工具";
}
