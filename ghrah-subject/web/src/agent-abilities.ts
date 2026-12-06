import type { PropType } from "vue";
import { defineComponent, h, ref } from "vue";
import type { AgentScope } from "./agent-manager-client.ts";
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
    const expanded = ref(false);
    const api = agentManagerApi(props.api);
    const page = usePage((cursor, signal) => api.abilities(props.scope, cursor, signal));
    const command = useCommands(props.api, () => page.read());

    return () => h("details", {
      class: "agent-abilities", onToggle: (event: Event) => {
        if (!(event.currentTarget instanceof HTMLDetailsElement)) return;
        expanded.value = event.currentTarget.open;
        if (expanded.value && !page.data.value.items.length && !page.loading.value) void page.read();
      },
    }, [
      h("summary", "能力管理"),
      expanded.value && h("section", { "aria-label": "Agent 能力管理", "aria-busy": page.loading.value }, [
        notice(page.error.value || command.error.value),
        h("button", { type: "button", disabled: page.loading.value || command.busy.value, onClick: () => page.read() }, "刷新能力"),
        !page.loading.value && !page.error.value && !page.data.value.items.length && page.data.value.next === null
          && h("p", "暂无已装配的能力。"),
        h("ul", { class: "agent-ability-members" }, page.data.value.items.map((item) => {
          const member = `${item.ref.package}.${item.ref.member}`;
          const scope = { ...props.scope, ref: { ...item.ref } };
          const canBind = item.allowed && item.bindable;
          return h("li", { key: `${member}@${item.ref.version}` }, [
            h("h5", `${member} · ${item.ref.version}`),
            item.description && h("p", item.description),
            h("p", item.allowed ? `已授权${item.source === "template" ? " · 来自模板" : ""}` : "未授权"),
            !item.grantable && !item.allowed && h("p", "当前运行环境不满足授予条件。"),
            props.editable && (item.allowed || item.grantable) && h("button", {
              type: "button", disabled: command.busy.value,
              onClick: () => command.run(item.allowed ? "project-agent-ability-revoke" : "project-agent-ability-grant", scope),
            }, item.allowed ? "撤销授权" : "授予"),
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
        })),
        more(page.data.value.next !== null, page.loading.value || command.busy.value, () => page.read(true)),
      ]),
    ]);
  },
});
