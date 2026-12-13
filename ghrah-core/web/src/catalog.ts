import { defineComponent, h, ref } from "vue";
import type { PropType } from "vue";
import type { AbilityHost, PackageGroup, PackageVersion } from "./ability-client.ts";
import { hostName } from "./ability-client.ts";
import type { CardState } from "./package-list.ts";
import { packageCard, packageSource, preferred, sourceLabels } from "./package-list.ts";

const filters = { all: "全部", ...sourceLabels, attention: "有问题" } as const;
const sourceOrder = ["installed", "component", "builtin"] as const;
const sorts = { name: "名称", members: "成员数", origin: "来源" } as const;
const views = { grouped: "按宿主分组", flat: "平铺" } as const;
const kinds = { builtin: "内建", installed: "安装目录", component: "预装服务", delegated: "受托服务" };
type Configure = (host: AbilityHost, enabled: boolean, target: { package: string; version: string } | null) => void;

function choices<T extends string>(
  labels: Record<T, string>, selected: T, choose: (value: T) => void, name: string, className: string,
) {
  return h("div", { class: className, role: "group", "aria-label": name },
    (Object.keys(labels) as T[]).map((key) => h("button", {
      type: "button", class: className + "-button", "aria-pressed": selected === key,
      onClick: () => choose(key),
    }, labels[key])));
}

const needsAttention = (group: PackageGroup) => group.versions.some(({ problem }) => problem);
const count = (group: PackageGroup) => {
  const version = preferred(group);
  return version ? version.operations.length + version.skills.length : 0;
};

export default defineComponent({
  props: {
    groups: { type: Array as PropType<PackageGroup[]>, required: true },
    hosts: { type: Array as PropType<AbilityHost[]>, required: true },
    configure: { type: Function as PropType<Configure>, required: true },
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

    function visibleGroups(host?: AbilityHost) {
      const needle = search.value.trim().toLowerCase();
      const candidates = host ? props.groups.map((group) => ({
        ...group, versions: group.versions.filter((v) => v.host === host.principal),
      })).filter((group) => group.versions.length > 0) : props.groups;
      const visible = candidates.filter((group) => {
        const owners = host ? [host] : props.hosts.filter((h) => group.versions.some((v) => v.host === h.principal));
        const names = [group.full_name, group.title, ...owners.flatMap((h) => [hostName(h), h.contract])];
        if (needle && !names.join(" ").toLowerCase().includes(needle)) {
          return false;
        }
        if (filter.value === "attention") return needsAttention(group);
        return filter.value === "all" || filter.value === packageSource(group);
      });
      return visible.sort((a, b) => {
        const byName = (a.title ?? a.full_name).localeCompare(b.title ?? b.full_name);
        if (sort.value === "members") return count(b) - count(a) || byName;
        if (sort.value === "origin") return sourceOrder.indexOf(packageSource(a)) - sourceOrder.indexOf(packageSource(b)) || byName;
        return byName;
      });
    }

    function hostHeader(host: AbilityHost, groups: PackageGroup[]) {
      const id = host.principal;
      const pending = groups.flatMap((g) => g.versions).filter((v) => v.effects && !v.effectsEnabled);
      return h("div", { class: "ability-host" }, [
        h("button", {
          type: "button", class: "ability-section-head", "aria-expanded": !collapsed.value.has(id),
          onClick: () => collapsed.value.has(id) ? collapsed.value.delete(id) : collapsed.value.add(id),
        }, [
          h("span", { class: "ability-section-chevron", "aria-hidden": "true" }, "⌄"),
          h("strong", hostName(host)), h("span", kinds[host.kind]),
          h("span", { class: "ability-section-count" }, groups.length + " 个包组"),
          host.online !== undefined && h("span", host.online ? `在线 · 已发布 ${host.published} 个操作` : "离线"),
          !host.enabled && h("span", { class: "ability-stat ability-stat-warn" }, "已停用"),
          pending.length > 0 && h("span", { class: "ability-stat ability-stat-warn" },
            pending.length + " 个版本未启用副作用"),
        ]),
        host.kind === "delegated" && h("button", {
          type: "button", disabled: props.refreshing, onClick: () => props.configure(host, !host.enabled, null),
        }, host.enabled ? "停用宿主" : "启用宿主"),
        host.contract && !collapsed.value.has(id) && h("div", { class: "ability-host-meta" },
          [host.contract, ...host.scope].join("  ·  ")),
      ]);
    }

    function detail(group: string, version: PackageVersion) {
      const host = props.hosts.find((item) => item.principal === version.host);
      if (!host || host.kind !== "delegated" || !version.effects) return props.state.detail(group, version);
      const enabled = version.effectsEnabled;
      return [
        h("section", { class: "ability-host-policy", "aria-label": "副作用管理" }, [
          h("strong", hostName(host) + " · " + group + "@" + version.version),
          ...Object.entries(version.effects).map(([member, effects]) =>
            h("div", [h("code", member), "  →  ", h("code", effects.join("、"))])),
          h("p", "启用后，宿主可按当前权限直接执行，也可要求用户确认。Agent 仍需单独授权。"),
          h("button", { type: "button", disabled: props.refreshing || (!host.enabled && !enabled),
            onClick: () => props.configure(host, !enabled, { package: group, version: version.version }),
          }, enabled ? "关闭本版本副作用" : "启用本版本副作用"),
        ]),
        props.state.detail(group, version),
      ];
    }

    return () => {
      const sections: { host?: AbilityHost; groups: PackageGroup[] }[] = view.value === "flat"
        ? [{ groups: visibleGroups() }]
        : props.hosts.map((host) => ({ host, groups: visibleGroups(host) }))
          .filter(({ groups, host }) => groups.length || (host.kind === "delegated" && !search.value && filter.value === "all"));
      const visible = sections.flatMap((section) => section.groups);
      const warnings = props.groups.filter(needsAttention).length;
      return h("section", { class: "ability-catalog", "aria-label": "能力包目录" }, [
        h("div", { class: "ability-overview" }, [
          h("div", { class: "ability-overview-main" }, [
            h("span", { class: ["ability-overview-dot", { "is-ready": props.groups.length > 0 }], "aria-hidden": "true" }),
            h("div", [
              h("p", { class: "ability-overview-title" }, "能力宿主与包组"),
              h("p", { class: "ability-overview-sub" },
                props.installed ? "已连接外部安装目录" : "外部能力安装目录不可用"),
            ]),
          ]),
          h("div", { class: "ability-overview-side" }, [
            h("span", { class: "ability-stat" }, props.hosts.length + " 个宿主"),
            h("span", { class: "ability-stat" }, props.groups.length + " 个包组"),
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
            "aria-label": "搜索能力包", placeholder: "搜索宿主、名称或包身份",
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
        ...sections.map(({host, groups}) =>
          h("section", { class: "ability-section", key: host?.principal ?? "flat" }, [
            host && hostHeader(host, groups),
            (!host || !collapsed.value.has(host.principal)) && h("ul", { class: "ability-groups" },
              groups.map((group) => packageCard(group, { ...props.state, detail }))),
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
