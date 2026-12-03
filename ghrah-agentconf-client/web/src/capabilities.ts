import { h } from "vue";
import type { JsonObject, Profile, Resolved } from "./client.ts";

const labels: Record<string, string> = {
  max_context_length: "最大上下文",
  max_output_length: "最大输出",
  max_input_length: "最大输入",
  dimensions: "向量维度",
  top_n: "最大返回数",
  supports_streaming: "流式输出",
  supports_function_calling: "函数调用",
  supports_reasoning: "推理",
  supports_vision: "视觉",
  supports_json_mode: "JSON 模式",
  input_modalities: "输入模态",
  output_modalities: "输出模态",
  languages: "语言",
  voices: "音色",
  supported_sizes: "图像尺寸",
  extra: "其他能力",
};

function display(value: Exclude<JsonObject[string], null>): string {
  if (typeof value === "boolean") return value ? "是" : "否";
  if (Array.isArray(value)) return value.join("、");
  return typeof value === "object" ? JSON.stringify(value) : String(value);
}

function capabilityDetails(values: JsonObject = {}, sources?: Record<string, string>) {
  const ordered = new Set([...Object.keys(labels), ...Object.keys(values)]);
  const rows = [...ordered].flatMap((field) => {
    const value = values[field];
    if (value == null) return [];
    const source = sources?.[field];
    return [
      h("dt", Object.hasOwn(labels, field) ? labels[field] : field),
      h("dd", [display(value), source && h("small", { class: "connections-note" }, " · " + source)]),
    ];
  });
  return rows.length ? h("dl", { class: "connections-capabilities" }, rows)
    : h("p", { class: "connections-note" }, "此档案没有声明能力字段。");
}

export function bindingView(profile: Profile | null, error: string) {
  return h("section", { class: "connections-capability-block", "aria-label": "所选能力档案" }, [
    h("h3", "能力摘要"),
    error && h("p", { role: "alert" }, error),
    profile && capabilityDetails(profile.capabilities),
  ]);
}

export function profileView(profile: Profile) {
  return h("div", [
    h("p", { class: "connections-note" }, [profile.model_key, profile.model_type, profile.origin].join(" · ")),
    capabilityDetails(profile.capabilities),
  ]);
}

export function resultView(result: Resolved) {
  return h("section", { class: "connections-capability-block", "aria-label": "解析结果" }, [
    h("h3", "解析结果"),
    h("dl", { class: "connections-capabilities" }, [
      ["模型提供方", result.provider_name], ["地址来源", result.base_url],
      ["密钥", result.api_key_configured ? "已配置" : "未配置"],
      ["请求模型", result.model_name], ["接口格式", result.api_format],
    ].flatMap(([label, value]) => [h("dt", label), h("dd", value)])),
    capabilityDetails(result.capabilities, result.capability_sources),
  ]);
}
