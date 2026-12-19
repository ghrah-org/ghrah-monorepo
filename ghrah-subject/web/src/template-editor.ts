import type { ObserverHost, ObserverSettingsPageScope } from "@ghrah/observer-web/host";
import type { PropType } from "vue";
import { computed, defineComponent, h, nextTick, onBeforeUnmount, onMounted, shallowReactive, ref, shallowRef, useId, watch } from "vue";
import { changeOption, optionFields, optionValue, preview } from "./template-policy.ts";
import TemplateAbilities from "./template-abilities.ts";
import { updateTemplate } from "./template-receipts.ts";
import type { Template, TemplateContent, TemplateMember, TemplatePackageOptions } from "./template-client.ts";
import { distinctMembers, errorMessage, templatesApi } from "./template-client.ts";

const manual = "manual";
const catalogPrefix = "endpoint:";

const defaultSystemPrompt = [
  "你是一个通用型 Agent，负责理解用户目标、拆分任务并调用可用工具完成工作。",
  "",
  "工作原则：",
  "1. 先确认目标、范围和约束；信息不足时先提出必要的澄清问题。",
  "2. 复杂任务先拆成可验证的步骤，再逐步执行并检查结果。",
  "3. 优先通过已获授的工具获取事实，不臆测文件、命令或外部系统的状态。",
  "4. 修改前说明将要做什么；破坏性、不可逆或会产生外部副作用的操作，先征得确认。",
  "5. 工具失败时说明失败原因和影响，不静默重试，也不伪造结果。",
  "6. 只处理任务所需的最小范围，不泄露凭据、隐私和内部配置。",
  "7. 最终回答先给结论，再给关键依据和后续建议；保持简洁、准确、可执行。",
].join("\n");

function draft(template: Template | null) {
  return {
    namespace: template?.namespace ?? "", name: template?.name ?? "",
    title: template?.title ?? "", description: template?.description ?? "",
    icon: template?.icon ?? "", tags: template?.tags.join(", ") ?? "", deprecated: template?.deprecated ?? false,
    endpoint_name: template?.endpoint_name ?? "",
    system_prompt: template?.system_prompt ?? defaultSystemPrompt,
    max_iterations: String(template?.max_iterations ?? -1),
    communication_timeout: String(template?.communication_timeout ?? 300),
    available_members: template?.available_members.slice() ?? [],
    model_overrides: template?.model_overrides ?? null,
    window: template?.window ?? null,
    overrides: template?.overrides ?? null,
    removeDenied: false,
  };
}

export default defineComponent({
  props: {
    host: { type: Object as PropType<ObserverHost>, required: true },
    scope: { type: Object as PropType<ObserverSettingsPageScope>, default: undefined },
    template: { type: Object as PropType<Template | null>, default: null },
  },
  emits: {
    close: () => true,
    saved: (_value: Template) => true,
  },
  setup(props, { emit }) {
    const api = templatesApi(props.host);
    const formId = useId();
    const endpointId = formId + "-endpoint";
    const form = shallowReactive(draft(props.template));
    const policy = computed(() => preview({
      window: form.window, overrides: form.overrides, model_overrides: form.model_overrides,
      path_request: props.template?.path_request ?? [],
    }));
    const baseline = ref(JSON.stringify(form));
    const dirty = computed(() => JSON.stringify(form) !== baseline.value);
    const pending = ref(false);
    const ask = ref(false);
    const editor = ref<HTMLElement | null>(null);
    const continueButton = ref<HTMLButtonElement | null>(null);
    const failure = ref("");
    const choices = shallowRef<TemplatePackageOptions[]>([]);
    const endpoints = shallowRef<string[]>([]);
    const choicesLoading = ref(false);
    const endpointFailure = ref("");
    const choiceFailure = ref("");
    const choicesReady = ref(false);
    const endpointMode = ref(form.endpoint_name ? manual : "");
    const life = new AbortController();
    let optionsRequest: AbortController | undefined;
    let createKey: { payload: string; id: string } | undefined;

    const canSubmit = computed(() => {
      if (!props.template && (form.namespace.trim() === "" || form.name.trim() === "")) return false;
      if (form.endpoint_name.trim() === "" && (!props.template || props.template.endpoint_name !== null)) return false;
      if (!choicesReady.value || choicesLoading.value || choiceFailure.value !== "") return false;
      return true;
    });

    watch(dirty, (value) => props.scope?.setDirty(value), { flush: "sync" });
    watch(pending, (value) => props.scope?.setPending(value), { flush: "sync" });
    onBeforeUnmount(() => {
      life.abort();
      optionsRequest?.abort();
      props.scope?.setDirty(false);
      props.scope?.setPending(false);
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
      choicesReady.value = false;
      choiceFailure.value = "";
      try {
        const result = await api.memberOptions(request.signal);
        if (!request.signal.aborted) {
          choices.value = result;
          choicesReady.value = true;
        }
      } catch {
        if (!request.signal.aborted) {
          // 失败可能发生在后续分页；保留已经读到的目录，不让一个瞬时错误清空用户正在查看的选项。
          choiceFailure.value = "成员目录暂不可用。";
        }
      } finally {
        if (!request.signal.aborted) choicesLoading.value = false;
      }
    }

    function setMembers(members: TemplateMember[]) {
      form.available_members = distinctMembers(members);
    }

    onMounted(() => {
      editor.value?.querySelector<HTMLElement>("input:not(:disabled), select:not(:disabled)")?.focus();
      void readEndpoints();
      void readChoices();
    });

    function requestClose() {
      if (pending.value) return;
      if (ask.value) {
        ask.value = false;
        void nextTick(() => continueButton.value?.focus());
      } else if (dirty.value) {
        ask.value = true;
        void nextTick(() => continueButton.value?.focus());
      } else {
        emit("close");
      }
    }

    async function save(event: SubmitEvent) {
      event.preventDefault();
      if (pending.value || ask.value || !canSubmit.value) return;
      const config: TemplateContent = {
        title: form.title.trim(), description: form.description, icon: form.icon.trim(), deprecated: form.deprecated,
        tags: form.tags.split(/[,，]/).map((tag) => tag.trim()).filter(Boolean),
        endpoint_name: form.endpoint_name || null, system_prompt: form.system_prompt,
        max_iterations: Number(form.max_iterations), communication_timeout: Number(form.communication_timeout),
        available_members: distinctMembers(form.available_members),
        model_overrides: form.model_overrides, window: form.window, overrides: form.overrides,
        ...(form.removeDenied && props.template?.path_request
          ? { path_request: props.template.path_request.filter((item) => !item.deny) } : {}),
      };
      pending.value = true;
      failure.value = "";
      try {
        let result;
        if (props.template) {
          result = await updateTemplate(api, props.template, config, life.signal);
        } else {
          const body = { ...config, namespace: form.namespace.trim(), name: form.name.trim() };
          const payload = JSON.stringify(body);
          if (createKey?.payload !== payload) createKey = { payload, id: crypto.randomUUID() };
          result = await api.create(createKey.id, body, life.signal);
        }
        if (!life.signal.aborted) {
          props.scope?.setDirty(false);
          emit("saved", result);
        }
      } catch (error) {
        if (!life.signal.aborted) failure.value = errorMessage(error,
          "保存结果尚未确认，草稿已保留。请核对模板列表。");
      } finally {
        if (!life.signal.aborted) pending.value = false;
      }
    }

    type Field = Exclude<keyof typeof form, "available_members" | "deprecated" | "model_overrides" | "window" | "overrides" | "removeDenied">;
    function field(name: Field, label: string, attrs: Record<string, unknown> = {}, hint?: string, multiline = false) {
      const id = formId + "-" + name;
      return h("div", { class: "template-form-field" }, [
        h("label", { for: id }, label),
        h(multiline ? "textarea" : "input", {
          id, "aria-describedby": hint ? id + "-hint" : undefined,
          value: form[name], ...attrs,
          onInput: (event: Event) => {
            const input = event.currentTarget;
            if (input instanceof HTMLInputElement || input instanceof HTMLTextAreaElement) form[name] = input.value;
          },
        }),
        hint ? h("small", { id: id + "-hint" }, hint) : null,
      ]);
    }

    return () => {
      const label = props.template ? "编辑 Agent 模板" : "新建 Agent 模板";
      const handEntered = endpointMode.value === manual;
      return h("div", { class: "template-dialog-scrim" }, [
        h("section", {
          ref: editor, class: "template-editor", role: "dialog", "aria-modal": "true", "aria-label": label,
          onKeydown: (event: KeyboardEvent) => {
            if (event.key === "Escape" && !event.isComposing) {
              event.preventDefault();
              event.stopPropagation();
              requestClose();
            }
          },
        }, [
          h("header", { class: "template-dialog-head" }, [
            h("h2", label),
            h("button", { type: "button", class: "template-dialog-close", "aria-label": "关闭", onClick: requestClose }, "×"),
          ]),
          h("form", { class: "template-form", onSubmit: save, inert: ask.value || pending.value }, [
            h("p", { class: "template-form-intro" },
              "模板是 Agent 的一次性配方：选一个模型端点、写清它要做什么，再勾上它可以用的成员。"),
            failure.value && h("p", { class: "templates-alert", role: "alert" }, failure.value),
            h("fieldset", { class: "template-form-group" }, [
              h("legend", "身份"),
              field("namespace", "命名空间", {
                required: true, disabled: !!props.template, placeholder: "demo",
                pattern: "[a-z][a-z0-9_.]*[a-z0-9]",
              }, "小写分组名（字母、数字、下划线）。和名称一起唯一标识模板，例如 demo.weekly。"),
              field("name", "名称", {
                required: true, disabled: !!props.template, placeholder: "weekly", pattern: "[a-z][a-z0-9_]*",
              }, "小写模板名，创建后不可修改。"),
              field("title", "显示标题", { placeholder: "周报助手" }),
              field("description", "说明", { placeholder: "按周汇总进展、生成周报草稿。", rows: 2 }, undefined, true),
              field("icon", "图标", { placeholder: "例如 📝" }),
              field("tags", "标签", { placeholder: "writing, weekly" }),
              h("label", { class: "template-form-check" }, [
                h("input", {
                  type: "checkbox", checked: form.deprecated,
                  onChange: (event: Event) => {
                    if (event.currentTarget instanceof HTMLInputElement) form.deprecated = event.currentTarget.checked;
                  },
                }), "标记为已废弃",
              ]),
            ]),
            h("fieldset", { class: "template-form-group" }, [
              h("legend", "模型与上限"),
              h("div", { class: "template-form-field" }, [
                h("label", { for: endpointId }, "模型端点"),
                h("select", {
                  id: endpointId, "aria-describedby": endpointId + "-hint",
                  value: endpointMode.value, required: props.template?.endpoint_name !== null,
                  onChange: (event: Event) => {
                    if (event.currentTarget instanceof HTMLSelectElement) {
                      endpointMode.value = event.currentTarget.value;
                      if (endpointMode.value !== manual) form.endpoint_name = endpointMode.value.slice(catalogPrefix.length);
                    }
                  },
                }, [
                  h("option", { value: "" }, "选择一个模型端点"),
                  ...endpoints.value.map((name) => h("option", { value: catalogPrefix + name }, name)),
                  h("option", { value: manual }, "手动输入模型名…"),
                ]),
                h("small", { id: endpointId + "-hint" }, endpoints.value.length === 0
                  ? "还没有配置 LLM 模型。可以先去「模型与 MCP」添加，或直接手填一个模型名。"
                  : "选项来自「模型与 MCP」里已配置的模型；名字在 Agent 启动时解析。"),
              ]),
              handEntered && field("endpoint_name", "端点名称", { required: true, placeholder: "例如 glm-5.3" }),
              endpointFailure.value && h("p", { class: "template-form-hint", role: "status" }, endpointFailure.value),
              field("system_prompt", "系统提示词", {
                rows: 13, placeholder: "你负责把零散进展整理成结构化周报：先列事实，再给结论。",
              }, undefined, true),
              field("max_iterations", "最大迭代数（-1 表示不限）", { type: "number", min: -1, required: true },
                "一次任务最多允许几轮工具调用。-1 表示不限；像 6 这样的小值能让运行更可控。"),
              field("communication_timeout", "通信超时（秒）", {
                type: "number", min: -1, step: "any", required: true,
              }, "单次模型调用最长等待多久，超过即中止。"),
            ]),
            h("fieldset", { class: "template-form-group" }, [
              h("legend", "模型参数"),
              h("p", { class: "template-form-hint" },
                "留空沿用端点默认值。Top K 仅适用于 Messages。Messages 的温度最大为 1，且不能同时设置温度和 Top P。"),
              h("div", { class: "template-option-grid" }, optionFields.map(([key, name, min, max]) => {
                const value = optionValue(form.model_overrides, key);
                return h("label", { class: "template-form-field" }, [
                  name, h("input", {
                    title: min + " 至 " + max + (min === 1 ? " 的整数" : ""),
                    type: "number", step: "any", placeholder: "端点默认",
                    value: typeof value === "number" ? String(value) : "",
                    onInput: (event: Event) => {
                      form.model_overrides = changeOption(form.model_overrides, key, (event.target as HTMLInputElement).value);
                    },
                  }),
                ]);
              })),
              policy.value.invalid.length > 0 && h("div", { class: "templates-alert" }, [
                h("p", "无法应用的模型字段包括 " + policy.value.invalid.join("、") + "。请修改或清空后重新填写。"),
                h("button", { type: "button", onClick: () => { form.model_overrides = null; } }, "清空模型覆盖参数"),
              ]),
              h("p", { class: "template-form-hint" }, "审批申请和正向路径申请仅作记录，不会授予权限。"),
              policy.value.window && h("button", { type: "button", onClick: () => { form.window = null; } },
                "清除无法执行的窗口设置（context_policy.window）"),
              policy.value.overrides && h("button", { type: "button", onClick: () => { form.overrides = null; } },
                "清除无法执行的上下文覆盖（context_policy.overrides）"),
              policy.value.denied.length > 0 && h("label", { class: "template-form-check" }, [
                h("input", { type: "checkbox", checked: form.removeDenied, onChange: (event: Event) => {
                  form.removeDenied = (event.target as HTMLInputElement).checked;
                } }),
                "从新修订移除 " + policy.value.denied.length + " 条无法执行的路径拒绝规则。需要这些限制时请保留，暂不创建。",
              ]),
            ]),
            h(TemplateAbilities, {
              options: choices.value, selected: form.available_members, loading: choicesLoading.value,
              failure: choiceFailure.value, retry: readChoices, disabled: pending.value, change: setMembers,
            }),
            h("footer", { class: "template-form-actions" }, [
              !canSubmit.value && h("p", { class: "template-form-hint template-form-need" },
                "保存条件：填好命名空间与名称，选择模型端点，并等待成员目录完整加载成功。目录失败时已选成员会保留，但不能保存。"),
              h("button", { type: "button", onClick: requestClose }, "取消"),
              h("button", { type: "submit", class: "template-primary", disabled: pending.value || !canSubmit.value },
                pending.value ? "保存中…" : "保存模板"),
            ]),
          ]),
        ]),
        ask.value && h("div", { class: "template-confirm" }, [
          h("section", {
            role: "alertdialog", "aria-modal": "true", "aria-label": "放弃模板编辑",
            onKeydown: (event: KeyboardEvent) => {
              if (event.key === "Escape" && !event.isComposing) {
                event.preventDefault();
                requestClose();
              }
            },
          }, [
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
