import type { PropType } from "vue";
import { computed, defineComponent, h, onMounted, onUnmounted, ref, useId } from "vue";
import type { AgentAbility, AgentScope } from "./agent-manager-client.ts";
import { agentManagerApi } from "./agent-manager-client.ts";
import type { ManagementApi } from "./api.ts";
import type { OptionMember, OptionVersion, TemplatePackageOptions } from "./template-client.ts";
import { errorMessage } from "./template-client.ts";
import { more, notice, useCommands, usePage } from "./controls.ts";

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
    const currentVersions = computed(() => new Map(
      page.data.value.items.map((item) => [item.ref.package, item.ref.version]),
    ));
    const currentMembers = computed(() => new Set(page.data.value.items.map((item) => item.ref.member)));

    function versionMembers(version: OptionVersion): OptionMember[] {
      return [...version.operations, ...version.skills]
        .filter((member) => !currentMembers.value.has(member.member));
    }
    function packageVersions(pkg: TemplatePackageOptions): OptionVersion[] {
      const current = currentVersions.value.get(pkg.full_name);
      return pkg.versions.filter((version) =>
        version.selectable && versionMembers(version).length > 0 && (!current || version.key === current));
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
    const currentMember = computed(() => {
      const members = currentVersion.value ? versionMembers(currentVersion.value) : [];
      return members.find((member) => member.member === memberKey.value) ?? members[0];
    });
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
    function switchVersion(item: AgentAbility, version: string): void {
      if (version === item.ref.version) return;
      changeItems(page.data.value.items.map((row) => row.ref.member === item.ref.member
        ? { ...row, ref: { ...row.ref, version } } : row));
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
      const added: AgentAbility = {
        ref: { package: pkg.full_name, version: version.key, member: member.member },
        description: member.description, kind: member.type, visible: true, bind: false,
        available: true, versions: pkg.versions.map((row) => row.key), bindings: [],
      };
      changeItems([...page.data.value.items, added]);
      memberKey.value = "";
    }
    function memberOption(member: OptionMember) {
      return h("option", { key: member.member, value: member.member }, member.description ? `${member.member} · ${member.description}` : member.member);
    }
    function addMemberForm() {
      if (!props.editable) return null;
      if (optionsLoading.value) return h("p", { role: "status" }, "正在读取能力目录…");
      if (optionsError.value) return notice(optionsError.value);
      if (!currentPackage.value || !currentVersion.value || !currentMember.value) {
        return options.value.length === 0 ? h("p", "暂无可添加的能力成员。") : null;
      }
      return h("div", { class: "agent-ability-add" }, [
        h("h5", "添加成员"),
        h("div", { class: "agent-ability-add-fields" }, [
          h("label", ["能力包", h("select", {
            "aria-label": "添加成员的能力包", value: currentPackage.value.full_name, disabled: command.busy.value,
            onChange: (event: Event) => { packageKey.value = selectedValue(event); versionKey.value = ""; memberKey.value = ""; },
          }, availablePackages.value.map((pkg) => h("option", { key: pkg.full_name, value: pkg.full_name }, `${pkg.full_name} · ${pkg.title}`)))]),
          h("label", ["版本", h("select", {
            "aria-label": "添加成员的版本", value: currentVersion.value.key, disabled: command.busy.value || packageVersions(currentPackage.value).length < 2,
            onChange: (event: Event) => { versionKey.value = selectedValue(event); memberKey.value = ""; },
          }, packageVersions(currentPackage.value).map((version) => h("option", { key: version.key, value: version.key }, version.label)))]),
          h("label", ["成员", h("select", {
            "aria-label": "添加的成员", value: currentMember.value.member, disabled: command.busy.value,
            onChange: (event: Event) => { memberKey.value = selectedValue(event); },
          }, versionMembers(currentVersion.value).map(memberOption))]),
          h("button", {
            type: "button", disabled: command.busy.value || page.loading.value, onClick: addMember,
          }, "添加成员"),
        ]),
        currentMember.value.description && h("p", { id: optionId, class: "agent-ability-member-description" }, currentMember.value.description),
      ]);
    }
    function versionSelect(item: AgentAbility) {
      const versions = [item.ref.version, ...item.versions.filter((version) => version !== item.ref.version)];
      return h("label", { class: "agent-ability-version" }, [
        "版本",
        h("select", {
          "aria-label": `${item.ref.member} 的版本`, value: item.ref.version,
          disabled: !props.editable || command.busy.value || page.loading.value,
          onChange: (event: Event) => switchVersion(item, selectedValue(event)),
        }, versions.map((version) => h("option", { key: version, value: version }, version))),
      ]);
    }
    function memberRow(item: AgentAbility) {
      return h("li", { key: item.ref.member }, [
        h("div", { class: "agent-ability-member-overview" }, [
          h("div", { class: "agent-ability-member-main" }, [
            h("div", { class: "agent-ability-member-head" }, [
              h("h6", item.ref.member),
              h("span", { class: "project-status-chip" }, item.kind === "skill" ? "技能" : item.kind === "mcp" ? "MCP" : "工具"),
              h("span", { class: "project-status-chip" }, item.visible ? "可见" : "不可见"),
              h("span", { class: "project-status-chip" }, item.bind ? "已绑定 · 已授权" : "未绑定 · 未授权"),
              !item.available && h("span", { class: "project-status-chip" }, "当前版本不可用"),
            ]),
            !props.editable && h("span", { class: "project-status-chip" }, item.ref.version),
            item.description && h("p", item.description),
          ]),
          props.editable && versionSelect(item),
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
      page.loading.value && !packageGroups.value.size && h("p", { role: "status" }, "正在读取能力…"),
      !page.loading.value && !page.error.value && !packageGroups.value.size && page.data.value.next === null
        && h("p", "该 Agent 的成员池为空，可在下方添加成员。"),
      [...packageGroups.value].map(([name, items], index) => h("section", {
        class: "agent-ability-package", key: name, "aria-labelledby": `${id}-package-${index}`,
      }, [
        h("h5", { id: `${id}-package-${index}` }, name),
        h("ul", { class: "agent-ability-members" }, items.map(memberRow)),
      ])),
      more(page.data.value.next !== null, page.loading.value || command.busy.value, () => page.read(true)),
      addMemberForm(),
    ]);
  },
});
