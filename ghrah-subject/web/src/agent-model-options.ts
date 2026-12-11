import type { PropType } from "vue";
import { defineComponent, h } from "vue";
import { fieldValue } from "./controls.ts";

export type ModelOptions = Record<string, unknown>;
export type EndpointProfile = Record<string, unknown>;

const capacities = [
  ["context_window_tokens", "上下文窗口覆盖（Token）", 256, 2147483647, 1],
  ["max_output_tokens", "输出上限覆盖（Token）", 1, 2147483647, 1],
  ["compaction_threshold", "自动压缩阈值（%）", 1, 100, 1],
] as const;
const sampling = [
  ["temperature", "温度", 0, 2, "any"],
  ["top_p", "Top p", 0, 1, "any"],
  ["top_k", "Top k", 1, 2147483647, 1],
] as const;
const capabilities = [
  ["tools", "工具调用"], ["vision", "图像输入"], ["reasoning", "推理强度控制"],
] as const;

export function readModelOptions(data: FormData): Record<string, number | boolean | string> {
  const options: Record<string, number | boolean | string> = {};
  for (const [key] of [...capacities, ...sampling]) {
    const value = fieldValue(data, key);
    if (value) options[key] = Number(value);
  }
  for (const [key] of capabilities) {
    const value = fieldValue(data, key);
    if (value) options[key] = value === "true";
  }
  const effort = fieldValue(data, "reasoning_effort");
  if (effort) options.reasoning_effort = effort;
  return options;
}

export const ModelOptionFields = defineComponent({
  props: {
    options: Object as PropType<ModelOptions | null>,
    profile: Object as PropType<EndpointProfile | null>,
    editable: Boolean,
    source: { type: String, required: true },
  },
  setup(props) {
    const inputs = (fields: typeof capacities | typeof sampling) => fields.map(([name, label, min, max, step]) =>
      h("label", { key: name }, [label, h("input", {
        name, type: "number", min, max, step, readonly: !props.editable,
        defaultValue: props.options?.[name] ?? "", placeholder: name === "compaction_threshold" ? "默认 85%" : "使用默认",
      })]));
    return () => {
      const profile = props.profile;
      const options = props.options;
      const window = options?.context_window_tokens ?? profile?.context_window_tokens;
      return h("fieldset", { disabled: !props.editable, class: "project-agent-config-form" }, [
        h("legend", "模型参数"),
        h("p", props.source),
        profile && h("p", `已保存端点 · ${profile.model} · ${profile.api_format}`),
        window != null && h("p", `当前配置窗口 ${window} Token`),
        ...inputs(capacities),
        ...capabilities.map(([name, label]) => {
          const inherited = profile?.[name];
          const fallback = inherited === true ? "端点支持" : inherited === false ? "端点关闭" : "端点待确认";
          const value = options?.[name];
          return h("label", { key: name }, [label, h("select", {
            name, value: value == null ? "" : String(value),
          }, [
            h("option", { value: "" }, `使用端点设置（${fallback}）`),
            h("option", { value: "true" }, "手动启用"),
            h("option", { value: "false" }, "手动关闭"),
          ])]);
        }),
        h("label", ["推理强度", h("select", { name: "reasoning_effort", value: options?.reasoning_effort ?? "" }, [
          h("option", { value: "" }, "使用端点默认"),
          h("option", { value: "low" }, "低"), h("option", { value: "medium" }, "中"),
          h("option", { value: "high" }, "高"),
        ])]),
        h("details", [
          h("summary", "高级采样设置"),
          ...inputs(sampling),
          profile && profile.api_format !== "anthropic.messages" && h("p", "当前接口支持温度和 Top p。Top k 适用于 Messages 接口。"),
        ]),
      ]);
    };
  },
});
