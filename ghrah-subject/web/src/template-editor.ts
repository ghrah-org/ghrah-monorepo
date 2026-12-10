import type { ObserverHost, ObserverSettingsPageScope } from "@ghrah/observer-web/host";
import type { PropType } from "vue";
import { computed, defineComponent, h, nextTick, onBeforeUnmount, onMounted, reactive, ref, shallowRef, watch } from "vue";
import TemplateAbilities from "./template-abilities.ts";
import type { AbilityChoice, AbilityRef, Template, TemplateContent } from "./template-client.ts";
import { errorMessage, memberKey, templatesApi } from "./template-client.ts";

const manual = "manual";
const catalogPrefix = "endpoint:";

function draft(template: Template | null) {
  return {
    namespace: template?.namespace ?? "", name: template?.name ?? "",
    title: template?.title ?? "", description: template?.description ?? "",
    tags: template?.tags.join(", ") ?? "", deprecated: template?.deprecated ?? false,
    endpoint_name: template?.endpoint_name ?? "", system_prompt: template?.system_prompt ?? "",
    max_iterations: String(template?.max_iterations ?? -1),
    communication_timeout: String(template?.communication_timeout ?? 300),
    abilities: template?.abilities.slice() ?? [],
  };
}

export default defineComponent({
  props: {
    host: { type: Object as PropType<ObserverHost>, required: true },
    scope: { type: Object as PropType<ObserverSettingsPageScope>, required: true },
    template: { type: Object as PropType<Template | null>, default: null },
  },
  emits: {
    close: () => true,
    saved: (_value: Template) => true,
  },
  setup(props, { emit }) {
    const api = templatesApi(props.host);
    const form = reactive(draft(props.template));
    const baseline = ref(JSON.stringify(form));
    const dirty = computed(() => JSON.stringify(form) !== baseline.value);
    const pending = ref(false);
    const ask = ref(false);
    const editor = ref<HTMLElement | null>(null);
    const continueButton = ref<HTMLButtonElement | null>(null);
    const failure = ref("");
    const choices = shallowRef<AbilityChoice[]>([]);
    const endpoints = shallowRef<string[]>([]);
    const choicesLoading = ref(false);
    const endpointFailure = ref("");
    const choiceFailure = ref("");
    const endpointMode = ref(form.endpoint_name ? manual : "");
    const life = new AbortController();
    let optionsRequest: AbortController | undefined;
    let previousFocus: HTMLElement | null = null;
    let createKey: { payload: string; id: string } | undefined;

    watch(dirty, (value) => props.scope.setDirty(value), { flush: "sync" });
    watch(pending, (value) => props.scope.setPending(value), { flush: "sync" });
    onBeforeUnmount(() => {
      life.abort();
      optionsRequest?.abort();
      props.scope.setDirty(false);
      props.scope.setPending(false);
    });

    async function readEndpoints() {
      try {
        const names = await api.endpoints(life.signal);
        if (life.signal.aborted) return;
        endpoints.value = names;
        if (names.includes(form.endpoint_name)) {
          endpointMode.value = catalogPrefix + form.endpoint_name;
        } else if (!props.template && !form.endpoint_name && !dirty.value && endpointMode.value === "") {
          const name = names.find((value) => value.toLowerCase().includes("default")) ?? names[0];
          if (name) {
            baseline.value = JSON.stringify({ ...form, endpoint_name: name });
            form.endpoint_name = name;
            endpointMode.value = catalogPrefix + name;
          }
        }
      } catch {
        if (!life.signal.aborted) endpointFailure.value = "无法读取模型端点，可手动填写 Agentconf 中的端点名称。";
      }
    }

    async function readChoices() {
      optionsRequest?.abort();
      const request = new AbortController();
      optionsRequest = request;
      choicesLoading.value = true;
      choiceFailure.value = "";
      try {
        const result = await api.choices(request.signal);
        if (!request.signal.aborted) choices.value = result;
      } catch {
        if (!request.signal.aborted) {
          choices.value = [];
          choiceFailure.value = "能力目录暂不可用，已选成员仍保留。";
        }
      } finally {
        if (!request.signal.aborted) choicesLoading.value = false;
      }
    }

    function choose(ref: AbilityRef, checked: boolean) {
      const key = memberKey(ref);
      const next = form.abilities.filter((item) => memberKey(item) !== key);
      if (checked) {
        const { package: packageName, version, member, kind } = ref;
        next.push({ package: packageName, version, member, kind });
      }
      form.abilities = next;
    }

    function defaultBinding(ref: AbilityRef, name: string | null) {
      form.abilities = form.abilities.map((item) =>
        memberKey(item) === memberKey(ref) ? { ...item, default_binding: name } : item,
      );
    }

    onMounted(() => {
      editor.value?.querySelector<HTMLElement>("input:not(:disabled)")?.focus();
      void readEndpoints();
      void readChoices();
    });

    function requestClose() {
      if (pending.value) return;
      if (ask.value) {
        ask.value = false;
        void nextTick(() => previousFocus?.focus());
      } else if (dirty.value) {
        previousFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null;
        ask.value = true;
        void nextTick(() => continueButton.value?.focus());
      } else {
        emit("close");
      }
    }

    async function save(event: SubmitEvent) {
      event.preventDefault();
      if (pending.value || ask.value) return;
      const config: TemplateContent = {
        title: form.title.trim(), description: form.description, deprecated: form.deprecated,
        tags: form.tags.split(/[,，]/).map((tag) => tag.trim()).filter(Boolean),
        endpoint_name: form.endpoint_name || null, system_prompt: form.system_prompt,
        max_iterations: Number(form.max_iterations), communication_timeout: Number(form.communication_timeout),
        abilities: form.abilities,
      };
      pending.value = true;
      failure.value = "";
      try {
        let result;
        if (props.template) {
          result = await api.update(props.template, config, life.signal);
        } else {
          const body = { ...config, namespace: form.namespace.trim(), name: form.name.trim() };
          const payload = JSON.stringify(body);
          if (createKey?.payload !== payload) createKey = { payload, id: crypto.randomUUID() };
          result = await api.create(createKey.id, body, life.signal);
        }
        if (!life.signal.aborted) {
          props.scope.setDirty(false);
          emit("saved", result);
        }
      } catch (error) {
        if (!life.signal.aborted) failure.value = errorMessage(error, "保存模板失败，请重试。");
      } finally {
        if (!life.signal.aborted) pending.value = false;
      }
    }

    type Field = Exclude<keyof typeof form, "abilities" | "deprecated">;
    function field(name: Field, label: string, attrs: Record<string, unknown> = {}, multiline = false) {
      return h("label", { class: "template-form-field" }, [
        h("span", label),
        h(multiline ? "textarea" : "input", {
          value: form[name], ...attrs,
          onInput: (event: Event) => {
            const input = event.currentTarget;
            if (input instanceof HTMLInputElement || input instanceof HTMLTextAreaElement) form[name] = input.value;
          },
        }),
      ]);
    }

    return () => {
      const label = props.template ? "编辑 Agent 模板" : "新建 Agent 模板";
      const handEntered = endpointMode.value === manual;
      return h("section", {
        ref: editor, class: "template-editor", role: "dialog", "aria-label": label,
        onKeydown: (event: KeyboardEvent) => {
          if (event.key === "Escape" && !event.isComposing) {
            event.preventDefault();
            event.stopPropagation();
            requestClose();
          }
        },
      }, [
        h("h2", label),
        failure.value && h("p", { class: "templates-alert", role: "alert" }, failure.value),
        h("form", { class: "template-form", onSubmit: save, inert: ask.value || pending.value }, [
          h("fieldset", { class: "template-form-group" }, [
            h("legend", "模板身份"),
            field("namespace", "命名空间", { required: true, disabled: !!props.template, pattern: "[a-z][a-z0-9_.]*[a-z0-9]" }),
            field("name", "名称", { required: true, disabled: !!props.template, pattern: "[a-z][a-z0-9_]*" }),
            field("title", "显示标题"),
            field("description", "说明", { rows: 2 }, true),
            field("tags", "标签", { placeholder: "以逗号分隔" }),
            h("label", { class: "template-form-check" }, [
              h("input", {
                type: "checkbox", checked: form.deprecated,
                onChange: (event: Event) => {
                  if (event.currentTarget instanceof HTMLInputElement) form.deprecated = event.currentTarget.checked;
                },
              }), "标为弃用",
            ]),
          ]),
          h("fieldset", { class: "template-form-group" }, [
            h("legend", "模型与上下文"),
            h("label", { class: "template-form-field" }, [
              h("span", "模型端点"),
              h("select", {
                value: endpointMode.value, required: true,
                onChange: (event: Event) => {
                  if (event.currentTarget instanceof HTMLSelectElement) {
                    endpointMode.value = event.currentTarget.value;
                    if (endpointMode.value !== manual) form.endpoint_name = endpointMode.value.slice(catalogPrefix.length);
                  }
                },
              }, [
                h("option", { value: "" }, "选择 Agentconf 模型端点"),
                ...endpoints.value.map((name) => h("option", { value: catalogPrefix + name }, name)),
                h("option", { value: manual }, "手动填写"),
              ]),
            ]),
            handEntered && field("endpoint_name", "端点名称", { required: true }),
            endpointFailure.value && h("p", { class: "template-form-hint", role: "status" }, endpointFailure.value),
            field("system_prompt", "系统提示词", { rows: 6 }, true),
            field("max_iterations", "轮次上限", { type: "number", min: -1, required: true }),
            field("communication_timeout", "通信超时（秒）", { type: "number", min: -1, step: "any", required: true }),
          ]),
          h(TemplateAbilities, {
            choices: choices.value, selected: form.abilities, loading: choicesLoading.value,
            failure: choiceFailure.value, retry: readChoices, choose, defaultBinding,
          }),
          h("div", { class: "templates-actions" }, [
            h("button", { type: "button", onClick: requestClose }, "取消"),
            h("button", { type: "submit", class: "template-primary" }, pending.value ? "保存中…" : "保存模板"),
          ]),
        ]),
        ask.value && h("div", { class: "instance-settings-scrim" }, [
          h("section", { role: "alertdialog", "aria-modal": "true", "aria-label": "放弃模板编辑" }, [
            h("h2", "放弃模板编辑"), h("p", "未保存的更改将丢失。"),
            h("div", [
              h("button", { ref: continueButton, type: "button", onClick: requestClose }, "继续编辑"),
              h("button", { type: "button", onClick: () => emit("close") }, "放弃更改"),
            ]),
          ]),
        ]),
      ]);
    };
  },
});
