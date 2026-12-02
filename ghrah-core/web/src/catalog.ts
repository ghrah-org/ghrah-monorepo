import { defineComponent, h, ref } from "vue";
import type { PropType } from "vue";
import type { PackageGroup } from "./ability-client.ts";
import type { CardState } from "./package-list.ts";
import { packageCard, preferred } from "./package-list.ts";

const filters = { all: "全部", builtin: "内核件", installed: "已安装", attention: "有问题" } as const;
const sorts = { name: "名称", members: "成员数", origin: "来源" } as const;
const views = { grouped: "按来源分组", flat: "平铺" } as const;

function choices<T extends string>(
  labels: Record<T, string>, selected: T, choose: (value: T) => void, name: string, className: string,
) {
  return h("div", { class: className, role: "group", "aria-label": name },
    (Object.keys(labels) as T[]).map((key) => h("button", {
      type: "button", class: className + "-button", "aria-pressed": selected === key,
      onClick: () => choose(key),
    }, labels[key])));
}

const installed = (group: PackageGroup) => group.ability_type === "external";
const needsAttention = (group: PackageGroup) => group.versions.some(({ problem }) => problem);
const count = (group: PackageGroup) => {
  const version = preferred(group);
  return version ? version.operations.length + version.skills.length : 0;
};

export default defineComponent({
  props: {
    groups: { type: Array as PropType<PackageGroup[]>, required: true },
    state: { type: Object as PropType<CardState>, required: true },
    installed: Boolean, pending: Boolean, refreshing: Boolean,
    importPackage: Function as PropType<(event: MouseEvent) => void>,
    refresh: { type: Function as PropType<() => void>, required: true },
  },
  setup(props) {
    const search = ref("");
    const filter = ref<keyof typeof filters>("all");
    const sort = ref<keyof typeof sorts>("name");
    const view = ref<keyof typeof views>("grouped");
    const collapsed = ref(new Set<string>());

    function visibleGroups() {
      const needle = search.value.trim().toLowerCase();
      const visible = props.groups.filter((group) => {
        if (needle && !(group.full_name + " " + (group.title ?? "")).toLowerCase().includes(needle)) {
          return false;
        }
        if (filter.value === "installed") return installed(group);
        if (filter.value === "builtin") return !installed(group);
        if (filter.value === "attention") return needsAttention(group);
        return true;
      });
      return visible.sort((a, b) => {
        const byName = (a.title ?? a.full_name).localeCompare(b.title ?? b.full_name);
        if (sort.value === "members") return count(b) - count(a) || byName;
        if (sort.value === "origin") return Number(installed(a)) - Number(installed(b)) || byName;
        return byName;
      });
    }

    return () => {
      const visible = visibleGroups();
      const sections = view.value === "flat" ? [{ label: "", groups: visible }] : [
        { label: "已安装", groups: visible.filter(installed) },
        { label: "内核件", groups: visible.filter((group) => !installed(group)) },
      ];
      const warnings = props.groups.filter(needsAttention).length;
      return h("section", { class: "ability-catalog", "aria-label": "能力包目录" }, [
        h("div", { class: "ability-overview" }, [
          h("div", { class: "ability-overview-main" }, [
            h("span", { class: ["ability-overview-dot", { "is-ready": props.groups.length > 0 }], "aria-hidden": "true" }),
            h("div", [
              h("p", { class: "ability-overview-title" }, "能力包组"),
              h("p", { class: "ability-overview-sub" },
                props.installed ? "已连接外部安装目录" : "外部能力安装目录不可用"),
            ]),
          ]),
          h("div", { class: "ability-overview-side" }, [
            h("span", { class: "ability-stat" }, props.groups.length + " 个包"),
            h("span", { class: "ability-stat" },
              props.groups.reduce((sum, group) => sum + group.versions.length, 0) + " 个版本"),
            warnings > 0 && h("span", { class: "ability-stat ability-stat-warn" }, warnings + " 个待检查"),
            props.importPackage && h("button", { type: "button", disabled: props.refreshing,
              onClick: props.importPackage,
            }, "导入能力包"),
            h("button", { type: "button", disabled: props.refreshing, onClick: props.refresh }, "重新加载能力包"),
          ]),
        ]),
        h("div", { class: "ability-toolbar" }, [
          h("input", {
            type: "search", class: "ability-search field-input", value: search.value,
            "aria-label": "搜索能力包", placeholder: "搜索名称或包身份",
            onInput: (event: Event) => {
              if (event.currentTarget instanceof HTMLInputElement) search.value = event.currentTarget.value;
            },
          }),
          choices(filters, filter.value, (value) => { filter.value = value; }, "筛选", "ability-filter"),
          choices(views, view.value, (value) => { view.value = value; }, "目录视图", "ability-filter"),
        ]),
        h("div", { class: "ability-listhead" }, [
          h("span", visible.length + " 个匹配包组"),
          choices(sorts, sort.value, (value) => { sort.value = value; }, "排序", "ability-sort"),
        ]),
        ...sections.filter((section) => section.groups.length).map((section) =>
          h("section", { class: "ability-section", key: section.label }, [
            section.label && h("button", {
              type: "button", class: "ability-section-head", "aria-expanded": !collapsed.value.has(section.label),
              onClick: () => {
                if (collapsed.value.has(section.label)) collapsed.value.delete(section.label);
                else collapsed.value.add(section.label);
              },
            }, [
              h("span", { class: "ability-section-chevron", "aria-hidden": "true" }, "⌄"),
              h("span", section.label), h("span", { class: "ability-section-count" }, section.groups.length),
            ]),
            !collapsed.value.has(section.label) && h("ul", { class: "ability-groups" },
              section.groups.map((group) => packageCard(group, props.state))),
          ])),
        !visible.length && h("div", { class: "ability-empty" }, [
          h("p", props.pending ? "加载能力包组…" : "没有符合条件的能力包"),
          Boolean(search.value || filter.value !== "all") && h("button", {
            type: "button", onClick: () => { search.value = ""; filter.value = "all"; },
          }, "重置筛选"),
        ]),
      ]);
    };
  },
});
