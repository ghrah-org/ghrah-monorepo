import { h } from "vue";
import type { VNodeChild } from "vue";
import type { PackageGroup, PackageVersion } from "./ability-client.ts";

const issues: Record<string, string> = {
  lock_missing: "缺少安装记录",
  lock_invalid: "安装记录无效",
  lock_digest_mismatch: "文件摘要与安装记录不一致",
  definition_changed: "此版本的摘要与 Core 已登记的版本不一致",
  definition_unreadable: "能力定义不可读",
  identity_mismatch: "安装路径与能力身份不一致",
  content_unreadable: "能力内容或附件不可读",
};

export function issueLabel(issue: string): string {
  return issues[issue] ?? issue;
}

export function versionKey(group: string, version: string): string {
  return group + "@" + version;
}

export function preferred(group: PackageGroup): PackageVersion | undefined {
  return group.versions.find((version) => version.is_latest) ?? group.versions.at(-1);
}

export interface CardState {
  readonly groups: Set<string>;
  readonly versions: Set<string>;
  toggleGroup(group: string): void;
  toggleVersion(group: string, version: string): void;
  detail(group: string, version: PackageVersion): VNodeChild;
}

function pill(label: string, warning = false) {
  return h("span", { class: ["ability-pill", { "ability-pill-warn": warning }] }, label);
}

export const sourceLabels = { builtin: "内核件", component: "组件交付", installed: "已安装" } as const;

export function packageSource(group: PackageGroup): keyof typeof sourceLabels {
  return preferred(group)?.origin ?? (group.ability_type === "kernel" ? "builtin" : "installed");
}

export function packageCard(group: PackageGroup, state: CardState) {
  const title = group.title ?? group.full_name;
  const primary = preferred(group);
  const multi = group.versions.length > 1;
  const open = multi ? state.groups.has(group.full_name)
    : Boolean(primary && state.versions.has(versionKey(group.full_name, primary.version)));
  const problem = group.versions.find((version) => version.problem)?.problem;
  const label = sourceLabels[packageSource(group)];
  const sorted = [...group.versions].reverse();
  const hue = [...group.full_name].reduce((sum, ch) => (sum * 31 + ch.charCodeAt(0)) % 360, 0);
  return h("li", { class: "ability-package", "data-open": open, key: group.full_name }, [
    h("button", {
      type: "button", class: "ability-package-head", "aria-expanded": open,
      onClick: () => multi ? state.toggleGroup(group.full_name)
        : primary && state.toggleVersion(group.full_name, primary.version),
    }, [
      h("span", { class: "ability-package-tile", style: { "--pkg-hue": hue }, "aria-hidden": "true" },
        title.slice(0, 2).toUpperCase()),
      h("span", { class: "ability-package-id" }, [
        h("span", { class: "ability-package-titleline" }, [
          h("span", { class: "ability-package-title" }, title), pill(label),
          multi ? group.versions.some((v) => v.effects) && pill("含副作用")
            : primary?.effects && pill(primary.effectsEnabled ? "副作用已启用" : "副作用未启用", !primary.effectsEnabled),
          problem && pill(issueLabel(problem), true),
        ]),
        h("span", { class: "ability-package-sub" }, [
          h("code", group.full_name), multi && h("span", `${group.versions.length} 个版本`),
        ]),
      ]),
      h("span", { class: "ability-package-meta" }, [
        primary ? `${primary.operations.length} 工具 · ${primary.skills.length} 技能` : "",
        h("span", { class: "ability-package-chevron", "aria-hidden": "true" }, "⌄"),
      ]),
    ]),
    open && primary && h("div", { class: "ability-package-body" }, !multi
      ? [state.detail(group.full_name, primary)]
      : [h("ul", { class: "ability-version-list" }, sorted.map((version) => {
        const key = versionKey(group.full_name, version.version);
        const expanded = state.versions.has(key);
        return h("li", { class: "ability-version", key }, [
          h("button", {
            type: "button", class: "ability-version-head", "aria-expanded": expanded,
            onClick: () => state.toggleVersion(group.full_name, version.version),
          }, [
            h("span", { class: "ability-version-name" }, version.version),
            version.effects && pill(version.effectsEnabled ? "副作用已启用" : "副作用未启用", !version.effectsEnabled),
            version.is_latest && pill("最新安装版本"),
            version.problem && pill(issueLabel(version.problem), true),
            h("span", { class: "ability-version-meta" },
              `${version.operations.length + version.skills.length} 个成员`),
            h("span", { class: "ability-package-chevron", "aria-hidden": "true" }, "⌄"),
          ]),
          expanded && h("div", { class: "ability-version-body" }, [state.detail(group.full_name, version)]),
        ]);
      }))]),
  ]);
}
