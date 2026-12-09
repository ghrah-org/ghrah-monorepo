import type { PropType } from "vue";
import { computed, defineComponent, h, onMounted, useId } from "vue";
import type { AgentAbility, AgentScope } from "./agent-manager-client.ts";
import { agentManagerApi } from "./agent-manager-client.ts";
import type { ManagementApi } from "./api.ts";
import { field, fieldValue, more, notice, submit, useCommands, usePage } from "./controls.ts";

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
    const packages = computed(() => {
      const groups = new Map<string, AgentAbility[]>();
      for (const item of page.data.value.items) {
        const name = item.ref.package;
        const list = groups.get(name);
        if (list) list.push(item);
        else groups.set(name, [item]);
      }
      return groups;
    });
    onMounted(() => { void page.read(); });

    function memberRow(item: AgentAbility) {
      const scope = { ...props.scope, ref: { ...item.ref } };
      const canBind = item.allowed && item.bindable;
      return h("li", { key: `${item.ref.member}@${item.ref.version}` }, [
        h("div", { class: "agent-ability-member-overview" }, [
          h("div", { class: "agent-ability-member-main" }, [
            h("div", { class: "agent-ability-member-head" }, [
              h("h6", item.ref.member),
              h("span", { class: "project-status-chip" }, item.ref.version),
              h("span", { class: "project-status-chip" },
                item.allowed ? `已授权${item.source === "template" ? " · 来自模板" : ""}` : "未授权"),
            ]),
            item.description && h("p", item.description),
            !item.grantable && !item.allowed && h("p", "当前运行环境不满足授予条件。"),
          ]),
          props.editable && (item.allowed || item.grantable) && h("button", {
            type: "button", disabled: command.busy.value || page.loading.value,
            onClick: () => command.run(item.allowed ? "project-agent-ability-revoke" : "project-agent-ability-grant", scope),
          }, item.allowed ? "撤销授权" : "授予"),
        ]),
        item.bindings.length > 0 && h("ul", { "aria-label": "现有工具绑定" }, item.bindings.map((name) => h("li", { key: name }, [
          h("code", name), props.editable && h("button", {
            type: "button", disabled: command.busy.value,
            onClick: () => command.run("project-agent-ability-unbind", { ...props.scope, name }),
          }, `解绑 ${name}`),
        ]))),
        props.editable && canBind && h("form", {
          onSubmit: (event: Event) => submit(event, (data, form) => command.run("project-agent-ability-bind", {
            ...scope, name: fieldValue(data, "name"),
          }, () => form.reset())),
        }, [field("工具名", "name"), h("button", { type: "submit", disabled: command.busy.value }, "绑定工具")]),
      ]);
    }

    return () => h("section", {
      class: "project-agent-block", "aria-label": "Agent 能力管理", "aria-busy": page.loading.value,
    }, [
      h("header", { class: "project-agent-block-head" }, [
        h("h4", "能力管理"),
        h("button", { type: "button", disabled: page.loading.value || command.busy.value, onClick: () => page.read() }, "刷新能力"),
      ]),
      notice(page.error.value || command.error.value),
      page.loading.value && !packages.value.size && h("p", { role: "status" }, "正在读取能力…"),
      !page.loading.value && !page.error.value && !packages.value.size && page.data.value.next === null
        && h("p", "暂无已装配的能力。"),
      [...packages.value].map(([name, items], index) => h("section", {
        class: "agent-ability-package", key: name, "aria-labelledby": `${id}-package-${index}`,
      }, [
        h("h5", { id: `${id}-package-${index}` }, name),
        h("ul", { class: "agent-ability-members" }, items.map(memberRow)),
      ])),
      more(page.data.value.next !== null, page.loading.value || command.busy.value, () => page.read(true)),
    ]);
  },
});
