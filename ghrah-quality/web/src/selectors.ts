// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

/** 创建对话框的分组/搜索/提交体逻辑，从 origin `quality-create-dialog.vue` 的 script 迁移。 */

import type { CreateQualityTaskInput, QualitySkillOption } from "./types.ts";

export type AbilityGroup = {
  key: string;
  ability: string;
  version: string;
  title: string;
  origin: string;
  skills: QualitySkillOption[];
};

/** 按 `ability@version` 分组；搜索匹配 ability/title/全部 skill 名（不区分大小写）。 */
export function groupSkillsForPicker(skills: readonly QualitySkillOption[], search: string): AbilityGroup[] {
  const keyword = search.trim().toLowerCase();
  const map = new Map<string, AbilityGroup>();
  for (const option of skills) {
    const key = `${option.ability}@${option.version}`;
    const existing = map.get(key);
    if (existing) {
      existing.skills.push({ ...option });
      continue;
    }
    map.set(key, {
      key,
      ability: option.ability,
      version: option.version,
      title: option.title,
      origin: option.origin,
      skills: [{ ...option }],
    });
  }
  return [...map.values()].filter((group) => {
    if (!keyword) return true;
    const haystack = [group.ability, group.title, ...group.skills.map((item) => item.skill)]
      .join(" ")
      .toLowerCase();
    return haystack.includes(keyword);
  });
}

export function toggleExpanded(current: ReadonlySet<string>, key: string): Set<string> {
  const next = new Set(current);
  if (next.has(key)) next.delete(key);
  else next.add(key);
  return next;
}

export function isPicked(picked: QualitySkillOption | null, option: QualitySkillOption): boolean {
  return picked?.ability === option.ability && picked?.skill === option.skill;
}

export type CreateFormValues = {
  modelEndpoint: string;
  maxTurns: string;
  maxToolCalls: string;
  autoStart: boolean;
};

export type ManualValues = {
  ability: string;
  abilityVersion: string;
  skill: string;
  modelEndpoint: string;
};

export const DEFAULT_MAX_TURNS = "12";
export const DEFAULT_MAX_TOOL_CALLS = "40";

/** 选择项提交体：与 origin `submit()` 逐字段一致（空端点转 null，预算非法转 null）。 */
export function buildPickedInput(picked: QualitySkillOption, values: CreateFormValues): CreateQualityTaskInput {
  return {
    ability: picked.identity,
    ability_version: picked.version,
    skill: picked.skill,
    model_endpoint: values.modelEndpoint || null,
    max_turns: Number(values.maxTurns) || null,
    max_tool_calls: Number(values.maxToolCalls) || null,
    auto_start: values.autoStart,
  };
}

/**
 * 手工输入提交体：用于独立部署没有 agentconf/ability-package 目录、或目录加载失败时。
 * ability 直接提交用户输入的身份（不伪造 namespace 补全规则）。
 */
export function buildManualInput(manual: ManualValues, values: CreateFormValues): CreateQualityTaskInput {
  return {
    ability: manual.ability.trim(),
    ability_version: manual.abilityVersion.trim(),
    skill: manual.skill.trim(),
    model_endpoint: (manual.modelEndpoint.trim() || values.modelEndpoint || "") || null,
    max_turns: Number(values.maxTurns) || null,
    max_tool_calls: Number(values.maxToolCalls) || null,
    auto_start: values.autoStart,
  };
}

/** 手工输入是否齐全；返回缺失字段名或 null。 */
export function missingManualField(manual: ManualValues): "ability" | "abilityVersion" | "skill" | null {
  if (!manual.ability.trim()) return "ability";
  if (!manual.abilityVersion.trim()) return "abilityVersion";
  if (!manual.skill.trim()) return "skill";
  return null;
}
