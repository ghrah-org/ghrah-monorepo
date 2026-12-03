import { h } from "vue";
import type { Endpoint, JsonObject, Profile, Provider } from "./client.ts";
import { parseConnectionOptions } from "./option-merge.ts";

const modelTypes = ["llm", "embedding", "rerank"];
const formats = [
  "openai.chat_completions", "openai.responses", "openai.embeddings",
  "openai.audio.transcriptions", "openai.audio.speech", "anthropic.messages",
  "google.generate_content", "ollama.chat",
];

export interface ProviderDraft {
  kind: "provider";
  name: string;
  provider_type: string;
  base_url: string;
  api_key: string;
  clear: boolean;
  connection_options: string;
}

export interface EndpointDraft {
  kind: "endpoint";
  name: string;
  provider_name: string;
  model_name: string;
  model_type: string;
  api_format: string;
  custom_format: boolean;
  capabilities_key: string;
}

export type Draft = ProviderDraft | EndpointDraft;

export function providerDraft(row?: Provider): ProviderDraft {
  return {
    kind: "provider", name: row?.name_truncated ? "" : row?.name ?? "",
    provider_type: row?.provider_type_truncated ? "" : row?.provider_type ?? "",
    base_url: "", api_key: "", clear: false,
    connection_options: row?.connection_options === null ? "" : JSON.stringify(row?.connection_options ?? {}, null, 2),
  };
}

export function endpointDraft(row?: Endpoint): EndpointDraft {
  return {
    kind: "endpoint", name: row?.name_truncated ? "" : row?.name ?? "",
    provider_name: row?.provider_name ?? "",
    model_name: row?.model_name ?? "", model_type: row?.model_type ?? "llm",
    api_format: row?.api_format ?? formats[0]!, custom_format: !!row && !formats.includes(row.api_format),
    capabilities_key: row?.capabilities_key ?? "",
  };
}

export function changes(draft: Draft, original: Draft | null, creating: boolean): JsonObject {
  if (draft.kind === "endpoint") {
    const { kind, custom_format, ...fields } = draft;
    const config = { ...fields, capabilities_key: fields.capabilities_key || null };
    return Object.fromEntries(Object.entries(config).filter(([key, value]) =>
      creating || value !== (original?.kind === "endpoint"
        ? key === "capabilities_key" ? original.capabilities_key || null : original[key as keyof EndpointDraft]
        : undefined)));
  }
  const config: Record<string, JsonObject[string]> = {};
  for (const key of ["name", "provider_type"] as const) {
    if (creating || original?.kind !== "provider" || draft[key] !== original[key]) config[key] = draft[key];
  }
  if (draft.base_url.trim()) config.base_url = draft.base_url.trim();
  if (draft.clear) config.api_key = null;
  else if (draft.api_key) config.api_key = draft.api_key;
  if (draft.connection_options.trim() &&
      (creating || original?.kind !== "provider" || draft.connection_options !== original.connection_options)) {
    config.connection_options = parseConnectionOptions(draft.connection_options);
  }
  return config;
}

export function input(label: string, value: string, change: (value: string) => void, options: {
  required?: boolean; type?: string; placeholder?: string; list?: string; disabled?: boolean;
} = {}) {
  return h("label", { class: "connections-field" }, [
    h("span", label),
    h("input", {
      value, ...options, autocomplete: options.type === "password" ? "new-password" : "off",
      onInput: (event: Event) => change((event.target as HTMLInputElement).value),
    }),
  ]);
}

export function typeSelect(value: string, onChange: (value: string) => void, includeAll = false) {
  const choices = [...new Set([...modelTypes, ...(value ? [value] : [])])];
  return h("label", { class: "connections-field" }, [
    "模型用途",
    h("select", { value, onChange: (event: Event) => onChange((event.target as HTMLSelectElement).value) }, [
      includeAll && h("option", { value: "" }, "全部"),
      ...choices.map((type) => h("option", { value: type }, type)),
    ]),
  ]);
}

export function providerFields(draft: ProviderDraft, row: Provider | null) {
  return [
    input("名称", draft.name, (value) => { draft.name = value; }, {
      required: !row?.name_truncated, placeholder: row?.name_truncated ? "留空保留原名称" : undefined,
    }),
    input("提供方类型", draft.provider_type, (value) => { draft.provider_type = value; }, {
      required: !row?.provider_type_truncated,
      placeholder: row?.provider_type_truncated ? "留空保留原提供方类型" : undefined,
    }),
    input("基础地址", draft.base_url, (value) => { draft.base_url = value; }, {
      required: !row, type: "url", placeholder: row ? "留空保留原地址" : "https://…",
    }),
    row && h("small", { class: "connections-note" }, "已配置地址来源 " + row.base_url),
    input("密钥", draft.api_key, (value) => { draft.api_key = value; }, {
      type: "password", disabled: draft.clear, placeholder: row?.api_key_configured ? "留空保留" : "",
    }),
    row?.api_key_configured && h("label", { class: "connections-check" }, [
      h("input", { type: "checkbox", checked: draft.clear,
        onChange: (event: Event) => { draft.clear = (event.target as HTMLInputElement).checked; } }),
      "清除密钥",
    ]),
    h("label", { class: "connections-field" }, [
      "连接选项",
      h("textarea", {
        value: draft.connection_options, rows: 6,
        placeholder: row?.connection_options === null ? "当前配置较大，留空保留" : "{}",
        onInput: (event: Event) => { draft.connection_options = (event.target as HTMLTextAreaElement).value; },
      }),
      h("small", "JSON 中的 ********** 保留同一位置的原值。"),
    ]),
  ];
}

export function providerReferences(references: string[] | null) {
  return h("section", { class: "connections-capability-block", "aria-label": "引用该提供商的模型端点" }, [
    h("h3", "引用的模型端点"),
    references === null ? h("p", "无法读取引用的模型端点。")
      : references.length ? h("ul", references.map((name) => h("li", name)))
        : h("p", "没有模型端点引用该提供商。"),
  ]);
}

export function endpointFields(
  draft: EndpointDraft, row: Endpoint | null, providers: Provider[], profiles: Profile[], filter: string,
  updateFilter: (value: string) => void,
) {
  return [
    input("名称", draft.name, (value) => { draft.name = value; }, {
      required: !row?.name_truncated, placeholder: row?.name_truncated ? "输入新名称" : undefined,
    }),
    h("small", { class: "connections-note" }, row?.name_truncated
      ? "旧端点名称过长，标题仅显示摘要。输入最多 256 个字符的新名称可改名，留空保留原名称。"
      : "模型端点名称最多 256 个字符。"),
    h("label", { class: "connections-field" }, [
      "模型提供方",
      h("select", {
        value: draft.provider_name, required: true,
        onChange: (event: Event) => { draft.provider_name = (event.target as HTMLSelectElement).value; },
      }, [h("option", { value: "" }, "请选择"),
        ...(draft.provider_name && !providers.some(({ name }) => name === draft.provider_name)
          ? [h("option", { value: draft.provider_name }, draft.provider_name)] : []),
        ...providers.map((item) => h("option", {
          key: item.id, value: item.name,
          disabled: item.name_truncated && item.id !== row?.provider_id,
        }, item.name + (item.name_truncated && item.id !== row?.provider_id ? "（请先改名）" : "")))]),
    ]),
    input("请求模型", draft.model_name, (value) => { draft.model_name = value; }, { required: true }),
    typeSelect(draft.model_type, (value) => { draft.model_type = value; draft.capabilities_key = ""; }),
    h("label", { class: "connections-field" }, [
      "接口格式",
      h("select", {
        value: draft.custom_format ? "custom" : draft.api_format,
        onChange: (event: Event) => {
          const value = (event.target as HTMLSelectElement).value;
          draft.custom_format = value === "custom";
          draft.api_format = draft.custom_format ? "" : value;
        },
      }, [...formats.map((format) => h("option", { value: format }, format)), h("option", { value: "custom" }, "自定义")]),
    ]),
    draft.custom_format && input("自定义格式", draft.api_format,
      (value) => { draft.api_format = value; }, { required: true }),
    h("label", { class: "connections-field" }, [
      "能力档案",
      h("select", {
        value: draft.capabilities_key,
        onChange: (event: Event) => { draft.capabilities_key = (event.target as HTMLSelectElement).value; },
      }, [h("option", { value: "" }, "不绑定"),
        ...(draft.capabilities_key && !profiles.some(({ model_key }) => model_key === draft.capabilities_key)
          ? [h("option", { value: draft.capabilities_key }, draft.capabilities_key)] : []),
        ...profiles.map((profile) => h("option", { value: profile.model_key },
          profile.display_name + " (" + profile.model_key + ")"))]),
    ]),
    input("筛选档案", filter, updateFilter, { type: "search" }),
  ];
}
