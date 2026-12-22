import type { PropType } from "vue";
import { computed, defineComponent, h, reactive, ref } from "vue";
import type { OptionMember, OptionVersion, TemplateMember, TemplatePackageOptions } from "./template-client.ts";
import { distinctOptionMembers, memberKey, packageName } from "./template-client.ts";

interface PendingSwitch {
  pkg: TemplatePackageOptions;
  from: OptionVersion;
  to: OptionVersion;
  count: number;
}

/** 按添加顺序排列能力包，最近添加的排在前面，并保留搜索过滤。 */
export function orderAddedPackages(
  options: TemplatePackageOptions[],
  order: string[],
  query: string,
): TemplatePackageOptions[] {
  const needle = query.trim().toLowerCase();
  return order
    .map((name) => options.find((pkg) => pkg.full_name === name))
    .filter((pkg): pkg is TemplatePackageOptions => pkg !== undefined)
    .filter((pkg) => !needle || [pkg.full_name, pkg.namespace, pkg.name, pkg.title].some((value) => value.toLowerCase().includes(needle)));
}

/** 把新添加的能力包放在首位，同时避免目录重复项产生重复卡片。 */
export function withNewestPackage(order: string[], fullName: string): string[] {
  return [fullName, ...order.filter((name) => name !== fullName)];
}

/** 模板成员选择器：先添加能力包，再选明确版本，以整包或逐成员方式形成显式快照。 */
export default defineComponent({
  props: {
    options: { type: Array as PropType<TemplatePackageOptions[]>, required: true },
    selected: { type: Array as PropType<TemplateMember[]>, required: true },
    loading: { type: Boolean, required: true },
    failure: { type: String, required: true },
    retry: { type: Function as PropType<() => void>, required: true },
    disabled: { type: Boolean, required: false },
    change: { type: Function as PropType<(members: TemplateMember[]) => void>, required: true },
  },
  setup(props) {
    const query = ref("");
    const addQuery = ref("");
    const adding = ref(false);
    const expanded = ref(new Set<string>());
    const added = ref<string[]>([...new Set(props.selected.map(packageName))]);
    // 整包是交互快捷状态，不进入保存载荷；打开已有模板时不从成员数量推断它。
    const wholeMode = ref(new Set<string>());
    const versionChoice = reactive<Record<string, string>>({});
    const pendingSwitch = ref<PendingSwitch | null>(null);
    const versionEpoch = ref(0);
    const selectedKeys = computed(() => new Set(props.selected.map(memberKey)));
    const optionKeys = computed(() => new Set(props.options.flatMap((pkg) => pkg.versions.flatMap((version) =>
      memberList(version).map((row) => memberKey(toMember(pkg, version, row)))))));
    const visible = computed(() => orderAddedPackages(props.options, added.value, query.value));
    const addable = computed(() => {
      const needle = addQuery.value.trim().toLowerCase();
      return props.options.filter((pkg) => !added.value.includes(pkg.full_name) && pkg.versions.some((version) => version.selectable))
        .filter((pkg) => !needle || [pkg.full_name, pkg.title].some((value) => value.toLowerCase().includes(needle)));
    });
    const selectedGroups = computed(() => {
      const groups = new Map<string, { pkg: string; version: string; availability: string; members: TemplateMember[] }>();
      for (const item of props.selected) {
        const pkg = packageName(item);
        const version = item.version;
        const key = pkg + "\u0000" + version;
        // 目录读取失败时不能把快照误报为“成员已不存在”；可用性只有在目录成功返回后才可判断。
        const unknownDirectory = props.failure !== "" || (props.loading && props.options.length === 0);
        const group = groups.get(key) ?? {
          pkg, version,
          availability: unknownDirectory ? "" : optionKeys.value.has(memberKey(item)) ? "" : "当前目录未列出此成员或版本；已保存的快照不会自动替换或删除。",
          members: [],
        };
        group.members.push(item);
        groups.set(key, group);
      }
      return [...groups.values()];
    });

    function memberList(version: OptionVersion): OptionMember[] {
      return distinctOptionMembers([...version.operations, ...version.skills]);
    }
    function toMember(pkg: TemplatePackageOptions, version: OptionVersion, row: OptionMember): TemplateMember {
      return {
        namespace: pkg.namespace, name: pkg.name, member: row.member, type: row.type,
        version: version.recorded_version, ability_type: pkg.ability_type,
      };
    }
    function preferred(pkg: TemplatePackageOptions): OptionVersion {
      const chosen = pkg.versions.find((version) => version.is_latest && version.selectable)
        ?? pkg.versions.find((version) => version.selectable) ?? pkg.versions.find((version) => version.is_latest) ?? pkg.versions[0];
      if (!chosen) throw new TypeError("能力包没有版本选项");
      return chosen;
    }
    function activeVersion(pkg: TemplatePackageOptions): OptionVersion {
      const selected = props.selected.find((item) => packageName(item) === pkg.full_name);
      const recorded = selected?.version;
      const wanted = versionChoice[pkg.full_name] ?? recorded ?? preferred(pkg).key;
      return pkg.versions.find((version) => version.key === wanted) ?? preferred(pkg);
    }
    function isHistorical(pkg: TemplatePackageOptions): boolean {
      const selected = props.selected.find((item) => packageName(item) === pkg.full_name);
      if (!selected) return false;
      return !pkg.versions.some((version) => version.key === selected.version);
    }
    function setWhole(pkg: TemplatePackageOptions, enabled: boolean) {
      const next = new Set(wholeMode.value);
      if (enabled) next.add(pkg.full_name);
      else next.delete(pkg.full_name);
      wholeMode.value = next;
    }
    function replacePackage(pkg: TemplatePackageOptions, incoming: TemplateMember[]) {
      if (props.disabled) return;
      props.change([...props.selected.filter((item) => packageName(item) !== pkg.full_name), ...incoming]);
    }
    function toggleCard(pkg: TemplatePackageOptions) {
      const next = new Set(expanded.value);
      if (next.has(pkg.full_name)) next.delete(pkg.full_name);
      else next.add(pkg.full_name);
      expanded.value = next;
    }
    function addPackage(pkg: TemplatePackageOptions) {
      if (props.disabled || added.value.includes(pkg.full_name) || !pkg.versions.some((version) => version.selectable)) return;
      added.value = withNewestPackage(added.value, pkg.full_name);
      versionChoice[pkg.full_name] = preferred(pkg).key;
      expanded.value = new Set([...expanded.value, pkg.full_name]);
      adding.value = false;
      addQuery.value = "";
    }
    function removePackage(pkg: TemplatePackageOptions) {
      if (props.disabled) return;
      added.value = added.value.filter((name) => name !== pkg.full_name);
      expanded.value = new Set([...expanded.value].filter((name) => name !== pkg.full_name));
      setWhole(pkg, false);
      delete versionChoice[pkg.full_name];
      replacePackage(pkg, []);
    }
    function chooseVersion(pkg: TemplatePackageOptions, event: Event) {
      if (!(event.currentTarget instanceof HTMLSelectElement) || props.disabled) return;
      const wanted = event.currentTarget.value;
      if (wanted.startsWith("__historical:")) return;
      const target = pkg.versions.find((version) => version.key === wanted);
      if (!target || !target.selectable) return;
      const selected = props.selected.filter((item) => packageName(item) === pkg.full_name);
      const current = activeVersion(pkg);
      if (selected.length > 0 && current.key !== target.key) {
        pendingSwitch.value = { pkg, from: current, to: target, count: selected.length };
      } else {
        versionChoice[pkg.full_name] = target.key;
      }
    }
    function resolveSwitch(confirmed: boolean) {
      const pending = pendingSwitch.value;
      pendingSwitch.value = null;
      versionEpoch.value += 1;
      if (!pending || !confirmed) return;
      const { pkg, to } = pending;
      const wasWhole = wholeMode.value.has(pkg.full_name);
      versionChoice[pkg.full_name] = to.key;
      setWhole(pkg, false);
      if (wasWhole && to.selectable) {
        replacePackage(pkg, memberList(to).map((row) => toMember(pkg, to, row)));
        if (!props.disabled && to.selectable) setWhole(pkg, true);
      } else {
        replacePackage(pkg, []);
      }
    }
    function wholeState(pkg: TemplatePackageOptions, version: OptionVersion) {
      const members = memberList(version).map((row) => toMember(pkg, version, row));
      const count = members.filter((item) => selectedKeys.value.has(memberKey(item))).length;
      const whole = wholeMode.value.has(pkg.full_name) && !isHistorical(pkg);
      return {
        total: members.length, count, whole,
        enabled: !props.disabled && version.selectable && members.length > 0 && !isHistorical(pkg),
      };
    }
    function chooseWhole(pkg: TemplatePackageOptions, version: OptionVersion, event: Event) {
      if (!(event.currentTarget instanceof HTMLInputElement) || !version.selectable) return;
      versionChoice[pkg.full_name] = version.key;
      if (event.currentTarget.checked) {
        const members = memberList(version).map((row) => toMember(pkg, version, row));
        if (members.length === 0) return;
        setWhole(pkg, true);
        replacePackage(pkg, members);
      } else {
        // 取消整包不清空全选结果，只解锁逐项调整。
        setWhole(pkg, false);
      }
    }
    function chooseMember(pkg: TemplatePackageOptions, version: OptionVersion, row: OptionMember, event: Event) {
      if (!(event.currentTarget instanceof HTMLInputElement) || !version.selectable) return;
      const item = toMember(pkg, version, row);
      versionChoice[pkg.full_name] = version.key;
      const sameVersion = props.selected.filter((other) => packageName(other) === pkg.full_name &&
        other.version === item.version && other.ability_type === item.ability_type);
      if (event.currentTarget.checked) replacePackage(pkg, [...sameVersion.filter((other) => memberKey(other) !== memberKey(item)), item]);
      else replacePackage(pkg, sameVersion.filter((other) => memberKey(other) !== memberKey(item)));
    }
    function remove(item: TemplateMember) {
      if (props.disabled) return;
      setWhole({ full_name: packageName(item), namespace: item.namespace, name: item.name, title: "", ability_type: item.ability_type, versions: [] }, false);
      props.change(props.selected.filter((other) => memberKey(other) !== memberKey(item)));
    }

    function card(pkg: TemplatePackageOptions) {
      const version = activeVersion(pkg);
      const isOpen = expanded.value.has(pkg.full_name);
      const state = wholeState(pkg, version);
      const historical = isHistorical(pkg);
      const listed = new Set<string>();
      const rows: Array<{ title: string; kind: string; items: OptionMember[] }> = [
        { title: "工具", kind: "operation", items: version.operations },
        { title: "技能", kind: "skill", items: version.skills },
      ].map((row) => ({
        ...row,
        items: row.items.filter((item) => {
          if (listed.has(item.member)) return false;
          listed.add(item.member);
          return true;
        }),
      }));
      const versionLabel = (row: OptionVersion) => row.label
        + (row.is_latest ? " · 最新" : pkg.ability_type === "external" ? " · 历史版本" : "")
        + (row.selectable ? "" : " · 不可用");
      return h("article", { key: pkg.full_name, class: ["template-package-card", { "is-open": isOpen, "is-unavailable": historical || !version.selectable }] }, [
        h("header", { class: "template-package-summary" }, [
          h("button", {
            type: "button", class: "template-package-toggle", "aria-expanded": isOpen,
            onClick: () => toggleCard(pkg),
          }, [
            h("span", { class: "template-package-title" }, pkg.title || pkg.full_name),
            h("span", { class: "template-package-identity" }, pkg.full_name + (pkg.title ? " · " + pkg.full_name : "")),
            h("span", { class: "template-card-badge" }, pkg.ability_type === "kernel" ? "内核包" : "外部包"),
          ]),
          historical
            ? h("span", { class: "template-package-version is-readonly" }, "版本 " + versionLabel(historyVersion(pkg) ?? version) + " · 已卸载")
            : h("label", { class: "template-package-version-field" }, [
              h("span", "版本"),
              h("select", {
                key: pkg.full_name + ":" + versionEpoch.value,
                class: "template-package-version", value: version.key, disabled: props.disabled || pkg.versions.length < 2,
                "aria-label": pkg.full_name + " 版本", onChange: (event: Event) => chooseVersion(pkg, event),
              }, pkg.versions.map((row) => h("option", {
                key: row.key, value: row.key, disabled: !row.selectable, selected: row.key === version.key,
              }, versionLabel(row)))),
              h("small", "此模板只使用该版本"),
            ]),
          h("button", { type: "button", class: "template-package-remove", disabled: props.disabled, "aria-label": "移除能力包 " + pkg.full_name, onClick: () => removePackage(pkg) }, "移除该包"),
        ]),
        h("div", { class: "template-package-whole-row" }, [
          h("label", { class: "template-package-whole", title: state.enabled ? (state.whole ? "取消整包后可单独调整，已选成员保留" : "选择 " + versionLabel(version) + " 的全部可申请成员") : "该版本当前没有可申请的成员" }, [
            h("input", {
              type: "checkbox", checked: state.whole, indeterminate: !state.whole && state.count > 0,
              disabled: !state.enabled, "aria-label": "整包选择 " + pkg.full_name + " " + version.label,
              onChange: (event: Event) => chooseWhole(pkg, version, event),
            }),
            h("span", "整包 · 选择 " + version.label + " 的全部可申请成员（保存为具体成员）"),
          ]),
          state.count > 0 && h("span", { class: "template-package-count" }, "已选 " + state.count + " / " + state.total),
        ]),
        version.problem && h("p", { class: "template-package-problem", role: "status" }, "该版本当前不可用：" + version.problem),
        historical && h("p", { class: "template-package-problem", role: "status" }, "此模板保存的版本已不在当前目录中；快照仍然保留，可移除，不能扩充。"),
        isOpen && h("div", { class: "template-package-detail" }, [
          ...rows.filter((row) => row.items.length > 0).map((row) => h("section", { key: row.kind, class: "template-package-members" }, [
            h("h4", row.title + " · " + row.items.length + " 项"),
            ...row.items.map((member) => {
              const item = toMember(pkg, version, member);
              const key = memberKey(item);
              const active = selectedKeys.value.has(key);
              return h("label", { key, class: ["template-member-row", { "is-selected": active, "is-disabled": !version.selectable || state.whole }], title: state.whole ? "取消整包后可单独调整" : member.description }, [
                h("input", {
                  type: "checkbox", checked: active, disabled: props.disabled || !version.selectable || state.whole || historical,
                  onChange: (event: Event) => chooseMember(pkg, version, member, event),
                }),
                h("span", { class: "template-member-key" }, member.key),
                h("span", { class: "template-card-badge" }, member.type === "mcp" ? "MCP" : member.type === "skill" ? "技能" : "工具"),
                h("small", { class: "template-member-description" }, member.description || "暂无说明"),
              ]);
            }),
          ])),
          rows.every((row) => row.items.length === 0) && !historical && h("p", { class: "template-form-hint" }, version.problem ?? "此版本没有可选成员。"),
          !rows.some((row) => row.kind === "skill" && row.items.length > 0) && version.operations.length > 0 && h("p", { class: "template-form-hint" }, "该版本没有技能成员。"),
        ]),
      ]);
    }
    function historyVersion(pkg: TemplatePackageOptions): OptionVersion | null {
      const selected = props.selected.find((item) => packageName(item) === pkg.full_name);
      if (!selected) return null;
      return { key: selected.version, label: selected.version, recorded_version: selected.version, is_latest: false,
        selectable: false, problem: "当前目录不可用", operations: [], skills: [] };
    }

    return () => h("fieldset", { class: "template-form-group template-members-field", disabled: props.disabled }, [
      h("legend", "可用成员"),
      h("small", "模板只定义可选范围；创建 Agent 实例时再从中选用成员。每个能力包只能保留一个版本，整包只是快捷选择，保存的是显式成员快照。"),
      props.failure && h("p", { class: "template-form-hint template-directory-error", role: "status" }, [
        props.failure + " 已选成员仍保留，目录恢复前不能保存。 ",
        h("button", { type: "button", onClick: props.retry }, "重试目录"),
      ]),
      props.loading && h("p", { class: "template-form-hint", role: "status" }, "正在读取能力包目录…"),
      // 添加工具与选包面板固定在已选能力列表上方；列表按最近添加顺序从上往下动态增长。
      h("div", { class: "template-choice-tools" }, [
        h("input", {
          type: "search", value: query.value, placeholder: "搜索已添加的能力包或说明", "aria-label": "搜索能力包",
          onInput: (event: Event) => { if (event.currentTarget instanceof HTMLInputElement) query.value = event.currentTarget.value; },
        }),
        h("button", {
          type: "button", class: "template-add-package", disabled: props.disabled || props.loading || !!props.failure || addable.value.length === 0,
          "aria-expanded": adding.value, onClick: () => { adding.value = !adding.value; addQuery.value = ""; },
        }, "＋ 添加能力包"),
        h("span", { class: "template-form-hint" }, "已添加 " + added.value.length + " 个包 · 已选 " + props.selected.length + " 个成员"),
      ]),
      adding.value && h("section", { class: "template-add-picker", "aria-label": "添加能力包" }, [
        h("input", {
          type: "search", value: addQuery.value, placeholder: "搜索尚未添加的包名或标题", "aria-label": "搜索可添加的能力包", autofocus: true,
          onInput: (event: Event) => { if (event.currentTarget instanceof HTMLInputElement) addQuery.value = event.currentTarget.value; },
        }),
        h("div", { class: "template-add-results" }, addable.value.map((pkg) => h("button", {
          key: pkg.full_name, type: "button", onClick: () => addPackage(pkg),
        }, [
          h("strong", pkg.title || pkg.full_name),
          h("span", pkg.title ? pkg.full_name : ""),
          h("span", { class: "template-card-badge" }, pkg.ability_type === "kernel" ? "内核包" : "外部包"),
          h("span", { class: "template-form-hint" }, pkg.versions.filter((version) => version.selectable).length + " 个可选版本 · 默认 " + preferred(pkg).label),
        ]))),
        addable.value.length === 0 && h("p", { class: "template-form-hint" }, addQuery.value ? "没有匹配的可添加能力包。" : props.loading ? "目录仍在读取。" : "没有更多可添加的能力包。"),
        h("button", { type: "button", class: "template-add-cancel", onClick: () => { adding.value = false; addQuery.value = ""; } }, "收起"),
      ]),
      h("div", { class: "template-package-list" }, visible.value.map(card)),
      !props.loading && !props.failure && visible.value.length === 0 && h("p", { class: "template-form-hint" }, query.value ? "已添加的能力包中没有匹配项。" : "还没有添加能力包。点击「添加能力包」，选择版本后再挑选整包或单个成员。"),
      h("section", { class: "template-selected", "aria-label": "已选成员快照" }, [
        h("h4", "已选成员快照 " + props.selected.length),
        ...selectedGroups.value.map((group) => h("div", { key: group.pkg + group.version, class: "template-selected-group" }, [
          h("h5", [group.pkg + " · " + group.version, h("span", { class: "template-card-badge" }, group.members.length + " 项")]),
          group.availability && h("p", { class: "template-package-problem", role: "status" }, group.availability),
          h("ul", group.members.map((item) => h("li", { key: memberKey(item) }, [
            h("span", item.member),
            h("span", { class: "template-card-badge" }, item.type === "mcp" ? "MCP" : item.type === "skill" ? "技能" : "工具"),
            h("button", { type: "button", disabled: props.disabled, "aria-label": "移除 " + item.member, onClick: () => remove(item) }, "移除"),
          ]))),
        ])),
        props.selected.length === 0 && h("p", { class: "template-form-hint" }, "尚未选择成员。可以移除所有能力包并保存为不含可用成员的模板。"),
      ]),
      pendingSwitch.value && h("div", { class: "template-version-confirm" }, [
        h("section", { role: "alertdialog", "aria-label": "确认切换能力包版本" }, [
          h("h3", "切换 " + pendingSwitch.value.pkg.full_name + " 从 " + pendingSwitch.value.from.label + " 到 " + pendingSwitch.value.to.label + "？"),
          h("p", "新版本成员清单不同，当前已选的 " + pendingSwitch.value.count + " 个成员将被清空，保存后才会生效。"),
          h("div", [
            h("button", { type: "button", autofocus: true, onClick: () => resolveSwitch(false) }, "取消，保留原版本"),
            h("button", { type: "button", class: "template-primary", onClick: () => resolveSwitch(true) }, "确认切换"),
          ]),
        ]),
      ]),
    ]);
  },
});
