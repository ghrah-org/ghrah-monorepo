import type { PropType } from "vue";
import { computed, defineComponent, h, onMounted, onUnmounted, ref, useId } from "vue";
import type { AgentAbility, AgentScope } from "./agent-manager-client.ts";
import { agentManagerApi } from "./agent-manager-client.ts";
import type { ManagementApi } from "./api.ts";
import type { OptionMember, OptionVersion, TemplatePackageOptions } from "./template-client.ts";
import { errorMessage } from "./template-client.ts";
import { more, notice, useCommands, usePage } from "./controls.ts";
import {
  addablePackageVersions, switchablePackageVersions, newPoolMember, unaddedVersionMembers,
  withPackageMembers, withoutPackage, withSwitchedPackage,
} from "./agent-ability-pool.ts";

type MemberPayload = { ref: AgentAbility["ref"]; visible: boolean; bind: boolean };

function payload(items: AgentAbility[]): MemberPayload[] {
  return items.map((item) => ({
    ref: { ...item.ref }, visible: item.visible, bind: item.bind,
  }));
}

export const AgentAbilities = defineComponent({
  props: {
    api: { type: Object as PropType<ManagementApi>, required: true },
    scope: { type: Object as PropType<AgentScope>, required: true },
    editable: Boolean,
  },
  setup(props) {
    const id = useId();
    const api = agentManagerApi(props.api);
    const page = usePage((cursor, signal) => api.abilities(props.scope, cursor, signal));
    const command = useCommands(props.api, () => page.read());
    const options = ref<TemplatePackageOptions[]>([]);
    const optionsLoading = ref(false);
    const optionsError = ref("");
    const packageKey = ref("");
    const versionKey = ref("");
    const memberKey = ref("");
    const memberQuery = ref("");
    let optionRequest: AbortController | undefined;

    const packageGroups = computed(() => {
      const groups = new Map<string, AgentAbility[]>();
      for (const item of page.data.value.items) {
        const list = groups.get(item.ref.package);
        if (list) list.push(item);
        else groups.set(item.ref.package, [item]);
      }
      return groups;
    });
    const optionPackages = computed(() =>
      new Map(options.value.map((pkg) => [pkg.full_name, pkg])));
    const installed = computed(() =>
      new Set(page.data.value.items.map((item) => item.ref.package)));

    function packageVersions(pkg: TemplatePackageOptions): OptionVersion[] {
      return addablePackageVersions(page.data.value.items, pkg);
    }
    const availablePackages = computed(() =>
      options.value.filter((pkg) => packageVersions(pkg).length > 0));
    const currentPackage = computed(() =>
      availablePackages.value.find((pkg) => pkg.full_name === packageKey.value)
      ?? availablePackages.value[0]);
    const currentVersion = computed(() => {
      const versions = currentPackage.value ? packageVersions(currentPackage.value) : [];
      return versions.find((version) => version.key === versionKey.value) ?? versions[0];
    });
    const versionCandidates = computed(() => currentVersion.value
      ? unaddedVersionMembers(page.data.value.items, currentVersion.value) : []);
    const switchKeys = ref<Record<string, string>>({});

    function switchVersions(packageName: string): OptionVersion[] {
      const pkg = optionPackages.value.get(packageName);
      return pkg ? switchablePackageVersions(page.data.value.items, pkg) : [];
    }
    function switchTarget(packageName: string): OptionVersion | undefined {
      const versions = switchVersions(packageName);
      return versions.find((version) => version.key === switchKeys.value[packageName]) ?? versions[0];
    }
    const candidateMembers = computed(() => {
      const query = memberQuery.value.trim().toLocaleLowerCase();
      if (!query) return versionCandidates.value;
      return versionCandidates.value.filter((member) =>
        `${member.member} ${member.description}`.toLocaleLowerCase().includes(query));
    });
    const currentMember = computed(() =>
      candidateMembers.value.find((member) => member.member === memberKey.value) ?? candidateMembers.value[0]);
    const optionId = `${id}-member-option`;

    async function loadOptions(): Promise<void> {
      optionRequest?.abort();
      const request = new AbortController();
      optionRequest = request;
      optionsLoading.value = true;
      optionsError.value = "";
      try {
        const result = await props.api.templateMemberOptions(request.signal);
        if (request.signal.aborted) return;
        options.value = result;
      } catch (failure) {
        if (!request.signal.aborted) optionsError.value = errorMessage(failure, "无法读取可添加的能力成员。");
      } finally {
        if (optionRequest === request) optionsLoading.value = false;
      }
    }
    function selectedValue(event: Event): string {
      return event.target instanceof HTMLSelectElement ? event.target.value : "";
    }
    function changeItems(next: AgentAbility[]): void {
      void command.run("project-agent-ability-update-members", {
        project_id: props.scope.project_id, agent_id: props.scope.agent_id, members: payload(next),
      });
    }
    function switchPackage(packageName: string): void {
      const pkg = optionPackages.value.get(packageName);
      const target = switchTarget(packageName);
      if (!pkg || !target) return;
      const rows = page.data.value.items.filter((item) => item.ref.package === packageName);
      const installedVersions = [...new Set(rows.map((item) => item.ref.version))].join(" / ");
      const targetMembers = new Set([...target.operations, ...target.skills].map((member) => member.member));
      const existingMembers = new Set(rows.map((item) => item.ref.member));
      const removed = rows.filter((item) => !targetMembers.has(item.ref.member));
      const boundRemoved = removed.filter((item) => item.bind).length;
      const added = [...targetMembers].filter((member) => !existingMembers.has(member)).length;
      const message = `将 ${packageName} 从 ${installedVersions} 切换到 ${target.key}？\n\n`
        + "同名成员保留可见与绑定/授权状态，并更新到目标版本。"
        + `新增 ${added} 个成员，默认可见但不绑定。移除 ${removed.length} 个成员`
        + (removed.length ? "，其授权与工具绑定一并撤销" : "")
        + (boundRemoved ? `（其中 ${boundRemoved} 个当前已绑定）。` : "。")
        + "\n\n继续切换？";
      if (!window.confirm(message)) return;
      changeItems(withSwitchedPackage(page.data.value.items, pkg, target));
      switchKeys.value = { ...switchKeys.value, [packageName]: "" };
    }
    function removePackage(packageName: string): void {
      const rows = page.data.value.items.filter((item) => item.ref.package === packageName);
      if (!rows.length) return;
      const bound = rows.filter((item) => item.bind).length;
      const message = `将移除 ${packageName} 的全部 ${rows.length} 个成员`
        + (bound ? `，其中 ${bound} 个已绑定，将一并撤销授权与工具绑定` : "及其授权")
        + "。\n\n继续移除整包？";
      if (!window.confirm(message)) return;
      changeItems(withoutPackage(page.data.value.items, packageName));
    }
    function toggleBinding(item: AgentAbility): void {
      void command.run(item.bind ? "project-agent-ability-revoke" : "project-agent-ability-grant", {
        ...props.scope, ref: { ...item.ref },
      });
    }
    function removeMember(item: AgentAbility): void {
      changeItems(page.data.value.items.filter((row) => row.ref.member !== item.ref.member));
    }
    function addMember(): void {
      const pkg = currentPackage.value;
      const version = currentVersion.value;
      const member = currentMember.value;
      if (!pkg || !version || !member) return;
      changeItems([...page.data.value.items, newPoolMember(pkg, version, member)]);
      memberKey.value = "";
      memberQuery.value = "";
    }
    function addWholePackage(): void {
      const pkg = currentPackage.value;
      const version = currentVersion.value;
      if (!pkg || !version || versionCandidates.value.length === 0) return;
      changeItems(withPackageMembers(page.data.value.items, pkg, version));
      resetPicker();
    }
    function kindLabel(kind: OptionMember["type"]): string {
      return kind === "skill" ? "技能" : kind === "mcp" ? "MCP" : "工具";
    }
    function memberName(member: string): string {
      const index = member.lastIndexOf(".");
      return index >= 0 && index < member.length - 1 ? member.slice(index + 1) : member;
    }
    function resetPicker(): void {
      versionKey.value = "";
      memberKey.value = "";
      memberQuery.value = "";
    }
    function memberChoice(member: OptionMember) {
      const selected = member.member === currentMember.value?.member;
      return h("label", {
        key: member.member, class: "agent-ability-member-choice", "data-selected": String(selected),
      }, [
        h("input", {
          type: "radio", name: `${id}-member`, value: member.member, checked: selected,
          disabled: command.busy.value, "aria-label": member.member,
          onChange: () => { memberKey.value = member.member; },
        }),
        h("span", { class: "agent-ability-member-choice-body" }, [
          h("span", { class: "agent-ability-member-choice-title" }, [
            h("code", { title: member.member }, memberName(member.member)),
            h("span", { class: "project-status-chip" }, kindLabel(member.type)),
          ]),
          member.description && h("span", { class: "agent-ability-member-choice-description" }, member.description),
        ]),
      ]);
    }
    function addMemberForm() {
      if (!props.editable) return null;
      if (optionsLoading.value) return h("p", { role: "status", class: "agent-ability-catalog-status" }, "正在读取能力目录…");
      if (optionsError.value) return notice(optionsError.value);
      if (options.value.length === 0) return h("p", "暂无可添加的能力成员。");
      if (!currentPackage.value || !currentVersion.value) return null;
      return h("div", { class: "agent-ability-add", "aria-labelledby": `${id}-add-title` }, [
        h("div", { class: "agent-ability-add-head" }, [
          h("div", { class: "agent-ability-add-heading" }, [
            h("span", { class: "agent-ability-add-icon", "aria-hidden": "true" }, "+"),
            h("div", [
              h("h5", { id: `${id}-add-title` }, "添加成员"),
              h("p", installed.value.has(currentPackage.value.full_name)
                ? "已安装该能力包，只能继续补全当前版本的未添加成员；更换版本请使用包卡片上的整包切换。"
                : "从能力目录选择一个版本，可添加单个成员或一次添加整包；新成员默认可见但不绑定授权。"),
            ]),
          ]),
          h("span", { class: "agent-ability-add-count" }, `${versionCandidates.value.length} 个未添加`),
        ]),
        h("div", { class: "agent-ability-add-fields" }, [
          h("label", { class: "agent-ability-add-field" }, [
            h("span", { class: "agent-ability-add-label" }, "能力包"),
            h("select", {
              "aria-label": "添加成员的能力包", value: currentPackage.value.full_name, disabled: command.busy.value,
              onChange: (event: Event) => { packageKey.value = selectedValue(event); resetPicker(); },
            }, availablePackages.value.map((pkg) => h("option", { key: pkg.full_name, value: pkg.full_name },
              `${pkg.full_name} · ${pkg.title}${installed.value.has(pkg.full_name) ? "（已安装，补全当前版本）" : ""}`))),
          ]),
          h("label", { class: "agent-ability-add-field" }, [
            h("span", { class: "agent-ability-add-label" }, "版本"),
            h("select", {
              "aria-label": "添加成员的版本", value: currentVersion.value.key, disabled: command.busy.value || packageVersions(currentPackage.value).length < 2,
              onChange: (event: Event) => { versionKey.value = selectedValue(event); memberKey.value = ""; memberQuery.value = ""; },
            }, packageVersions(currentPackage.value).map((version) => h("option", { key: version.key, value: version.key }, version.label))),
          ]),
        ]),
        h("div", { class: "agent-ability-member-picker" }, [
          h("div", { class: "agent-ability-member-picker-head" }, [
            h("span", { class: "agent-ability-add-label" }, "成员"),
            versionCandidates.value.length > 4 && h("label", { class: "agent-ability-add-search" }, [
              h("span", { class: "agent-ability-add-search-label" }, "搜索"),
              h("input", {
                type: "search", value: memberQuery.value, disabled: command.busy.value,
                placeholder: "按名称或说明筛选", "aria-label": "搜索可添加的成员",
                onInput: (event: Event) => {
                  memberQuery.value = event.target instanceof HTMLInputElement ? event.target.value : "";
                  memberKey.value = "";
                },
              }),
            ]),
          ]),
          candidateMembers.value.length === 0
            ? h("div", { class: "agent-ability-add-empty" }, [
              h("p", `没有匹配“${memberQuery.value.trim()}”的成员。`),
              h("button", { type: "button", onClick: () => { memberQuery.value = ""; memberKey.value = ""; } }, "清除搜索"),
            ])
            : h("div", { class: "agent-ability-member-list", role: "radiogroup", "aria-label": "选择要添加的成员" },
              candidateMembers.value.map(memberChoice)),
          versionCandidates.value.length > 0 && h("div", { class: "agent-ability-add-selection" }, [
            currentMember.value && h("div", { class: "agent-ability-add-selected" }, [
              h("span", { class: "agent-ability-add-selected-label" }, "已选成员"),
              h("div", { class: "agent-ability-add-selected-title" }, [
                h("code", { title: currentMember.value.member }, currentMember.value.member),
                h("span", { class: "project-status-chip" }, kindLabel(currentMember.value.type)),
              ]),
              h("p", { id: optionId, class: "agent-ability-member-description" },
                currentMember.value.description || "该成员暂未提供说明。"),
            ]),
            h("div", { class: "agent-ability-add-actions" }, [
              h("button", {
                type: "button", class: "agent-ability-add-submit",
                disabled: command.busy.value || page.loading.value || !currentMember.value, onClick: addMember,
              }, [h("span", { "aria-hidden": "true" }, "+"), "添加所选成员"]),
              h("button", {
                type: "button", class: "agent-ability-add-submit agent-ability-add-whole",
                disabled: command.busy.value || page.loading.value, onClick: addWholePackage,
              }, installed.value.has(currentPackage.value.full_name)
                ? `补全当前版本（${versionCandidates.value.length} 个成员）`
                : `添加整包（${versionCandidates.value.length} 个成员）`),
            ]),
          ]),
        ]),
      ]);
    }
    function memberRow(item: AgentAbility) {
      return h("li", { key: item.ref.member }, [
        h("div", { class: "agent-ability-member-overview" }, [
          h("div", { class: "agent-ability-member-main" }, [
            h("div", { class: "agent-ability-member-head" }, [
              h("h6", item.ref.member),
              h("span", { class: "project-status-chip" }, kindLabel(item.kind)),
              h("span", { class: "project-status-chip" }, item.visible ? "可见" : "不可见"),
              h("span", { class: "project-status-chip" }, item.bind ? "已绑定 · 已授权" : "未绑定 · 未授权"),
              !item.available && h("span", { class: "project-status-chip" }, "当前版本不可用"),
            ]),
            h("span", { class: "project-status-chip" }, `版本 ${item.ref.version}`),
            item.description && h("p", item.description),
          ]),
          props.editable && h("button", {
            type: "button", disabled: command.busy.value || page.loading.value, onClick: () => toggleBinding(item),
          }, item.bind ? "解除绑定（撤销授权）" : "绑定并授权"),
          props.editable && h("button", {
            type: "button", disabled: command.busy.value || page.loading.value, onClick: () => removeMember(item),
          }, "移除成员"),
        ]),
        item.bindings.length > 0 && h("ul", { "aria-label": "现有工具绑定" }, item.bindings.map((name) => h("li", { key: name }, [
          h("code", name),
          props.editable && h("button", {
            type: "button", disabled: command.busy.value,
            onClick: () => void command.run("project-agent-ability-unbind", { ...props.scope, name }),
          }, `解绑 ${name}`),
        ]))),
      ]);
    }

    const missingMembers = computed(() => [...packageGroups.value.values()]
      .flat().filter((item) => item.bind && item.problem !== null));

    function packageActions(name: string) {
      if (!props.editable) return null;
      const versions = switchVersions(name);
      const target = switchTarget(name);
      const placeholder = optionsLoading.value ? "正在读取版本…" : optionsError.value ? "版本目录不可用" : "暂无其他可用版本";
      return h("div", { class: "agent-ability-package-actions" }, [
        h("label", [
          "整包切换版本",
          h("select", {
            "aria-label": `${name} 整包切换版本`, value: target?.key ?? "",
            disabled: command.busy.value || page.loading.value || !target,
            onChange: (event: Event) => {
              switchKeys.value = { ...switchKeys.value, [name]: selectedValue(event) };
            },
          }, target
            ? versions.map((version) => h("option", { key: version.key, value: version.key },
              version.label + (version.is_latest ? " · 最新" : "")))
            : [h("option", { value: "" }, placeholder)]),
        ]),
        target && h("button", {
          type: "button", disabled: command.busy.value || page.loading.value || !props.editable,
          onClick: () => switchPackage(name),
        }, `切换版本到 ${target.label}`),
        h("button", {
          type: "button", disabled: command.busy.value || page.loading.value || !props.editable,
          onClick: () => removePackage(name),
        }, "移除整包"),
      ]);
    }

    onMounted(() => { void page.read(); void loadOptions(); });
    onUnmounted(() => { optionRequest?.abort(); });

    return () => h("section", {
      class: "project-agent-block", "aria-label": "Agent 能力管理", "aria-busy": page.loading.value || command.busy.value,
    }, [
      h("header", { class: "project-agent-block-head" }, [
        h("h4", "能力管理"),
        h("p", "以下为当前 Agent 实例的成员池；版本、可见与绑定状态均为实例数据，绑定即授权。"),
        h("button", {
          type: "button", disabled: page.loading.value || command.busy.value,
          onClick: () => { void page.read(); void loadOptions(); },
        }, "刷新能力"),
      ]),
      notice(page.error.value || command.error.value),
      missingMembers.value.length > 0 && h("aside", { class: "agent-ability-missing", role: "alert" }, [
        h("strong", `${missingMembers.value.length} 个已绑定成员缺失实现`),
        h("p", "这些成员仍在实例成员池中，但当前无法执行；请恢复对应实现、切换到可用版本或解除绑定。"),
        h("ul", missingMembers.value.map((item) => h("li", { key: `${item.ref.package}:${item.ref.member}` }, [
          h("code", `${item.ref.member}@${item.ref.version || "未指定版本"}`),
          h("span", item.problem ?? ""),
        ]))),
      ]),
      page.loading.value && !packageGroups.value.size && h("p", { role: "status" }, "正在读取能力…"),
      !page.loading.value && !page.error.value && !packageGroups.value.size && page.data.value.next === null
        && h("p", "该 Agent 的成员池为空，可在下方添加成员。"),
      [...packageGroups.value].map(([name, items], index) => h("section", {
        class: "agent-ability-package", key: name, "aria-labelledby": `${id}-package-${index}`,
      }, [
        h("header", { class: "agent-ability-package-head" }, [
          h("h5", { id: `${id}-package-${index}` }, name),
          packageActions(name),
        ]),
        h("ul", { class: "agent-ability-members" }, items.map(memberRow)),
      ])),
      more(page.data.value.next !== null, page.loading.value || command.busy.value, () => page.read(true)),
      addMemberForm(),
    ]);
  },
});
