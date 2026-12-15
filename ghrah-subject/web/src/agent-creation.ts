import type { ObserverHost } from "@ghrah/observer-web/host";
import type { PropType } from "vue";
import { defineComponent, h, onMounted, onUnmounted, ref, shallowRef } from "vue";
import type { Arguments } from "./api.ts";
import { assemblyRequest, defaultsToBinding } from "./agent-assembly.ts";
import { fieldValue, notice, submit } from "./controls.ts";
import type { AbilityChoice } from "./template-client.ts";
import { memberKey, templatesApi } from "./template-client.ts";

const requirementLabels = {
  conversation_model: "需要对话模型",
  branch_context: "需要分支上下文",
} as const;

export const AgentCreation = defineComponent({
  props: {
    host: { type: Object as PropType<ObserverHost>, required: true },
    busy: { type: Boolean, required: true },
    create: { type: Function as PropType<(value: Arguments) => Promise<void>>, required: true },
  },
  setup(props) {
    const api = templatesApi(props.host);
    const lifetime = new AbortController();
    const available = shallowRef<AbilityChoice[] | null>(null);
    const chosen = shallowRef(new Set<string>());
    const aliases = shallowRef(new Map<string, string>());
    const name = ref("");
    const description = ref("");
    const error = ref("");
    const loading = ref(true);

    async function loadCatalog() {
      loading.value = true;
      error.value = "";
      try {
        const result = await api.choices(lifetime.signal);
        if (!lifetime.signal.aborted) available.value = result;
      } catch {
        if (!lifetime.signal.aborted) {
          available.value = null;
          error.value = "无法读取能力目录，请重试。";
        }
      } finally {
        if (!lifetime.signal.aborted) loading.value = false;
      }
    }

    onMounted(() => { void loadCatalog(); });
    onUnmounted(() => { lifetime.abort(); });

    function capabilityLabel(item: AbilityChoice) {
      const kind = item.kind === "skill" ? "技能" : "操作";
      const requirement = item.requirement === null ? "" : ` · ${requirementLabels[item.requirement]}`;
      const binding = item.kind === "operation" && !defaultsToBinding(item) ? " · 仅授权" : "";
      return `${item.version} · ${kind}${requirement}${binding}`;
    }

    return () => {
      const catalog = available.value;
      return h("div", { class: "project-agent-create" }, [
        notice(error.value),
        loading.value && h("p", { class: "project-agent-create-status", role: "status" }, "正在读取能力目录…"),
        !loading.value && catalog === null && h("button", {
          type: "button", class: "project-agent-create-retry", disabled: loading.value,
          onClick: () => { void loadCatalog(); },
        }, "重新读取能力目录"),
        catalog && h("form", {
          onSubmit: (event: Event) => submit(event, (data) => props.create(
            assemblyRequest(fieldValue(data, "name"), fieldValue(data, "description"), catalog, chosen.value, aliases.value),
          )),
        }, [
          h("label", ["Agent 名称", h("input", {
            name: "name", required: true, value: name.value,
            onInput: (event: Event) => { name.value = (event.currentTarget as HTMLInputElement).value; },
          })]),
          h("label", ["Agent 说明", h("input", {
            name: "description", value: description.value,
            onInput: (event: Event) => { description.value = (event.currentTarget as HTMLInputElement).value; },
          })]),
          h("fieldset", { disabled: props.busy }, [
            h("legend", `选择能力（已选 ${chosen.value.size} 项）`),
            h("p", catalog.length
              ? "直接选择此 Agent 可使用的能力。操作类能力可按需修改常驻工具名，技能无需绑定。"
              : "当前目录没有可用于装配的能力。"),
            ...catalog.map((item) => {
              const key = memberKey(item);
              const checked = chosen.value.has(key);
              const bind = defaultsToBinding(item);
              return h("div", { key, class: checked ? "is-selected" : undefined }, [
                h("label", { title: item.description }, [
                  h("input", {
                    type: "checkbox", checked, disabled: props.busy,
                    onChange: (event: Event) => {
                      const next = new Set(chosen.value);
                      if ((event.target as HTMLInputElement).checked) next.add(key);
                      else next.delete(key);
                      chosen.value = next;
                    },
                  }),
                  h("span", { class: "project-agent-create-member" }, [
                    h("strong", `${item.package}.${item.member} (${item.version})`),
                    h("small", capabilityLabel(item)),
                  ]),
                ]),
                checked && bind && h("label", [
                  "默认工具名 " + item.member,
                  h("input", {
                    value: aliases.value.get(key) ?? item.member, required: true, pattern: "[a-z][a-z0-9_]{0,63}",
                    onInput: (event: Event) => {
                      aliases.value = new Map(aliases.value).set(key, (event.currentTarget as HTMLInputElement).value);
                    },
                  }),
                ]),
                checked && !bind && h("span", { class: "project-agent-create-note" }, "仅授权，不常驻工具"),
              ]);
            }),
          ]),
          h("button", { type: "submit", disabled: props.busy }, "创建 Agent"),
        ]),
      ]);
    };
  },
});
