import type { PropType } from "vue";
import { defineComponent, h, ref } from "vue";
import { fieldValue } from "./controls.ts";

export type ModelOptions = Record<string, unknown>;
export type EndpointProfile = Record<string, unknown>;

const capacities = [
  ["context_window_tokens", "上下文窗口覆盖（Token）", 256, 2147483647, 1],
  ["max_output_tokens", "输出上限覆盖（Token）", 1, 2147483647, 1],
] as const;
const compaction = [
  ["payload_fold_percent", "单项答复与工具内容折叠比例（%）", 1, 100, 1],
  ["compaction_threshold", "自动压缩阈值（%）", 1, 100, 1],
  ["compaction_max_output_tokens", "摘要输出上限（Token）", 1, 2147483647, 1],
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
  for (const [key] of [...capacities, ...compaction, ...sampling]) {
    const value = fieldValue(data, key);
    if (value) options[key] = Number(value);
  }
  for (const [key] of capabilities) {
    const value = fieldValue(data, key);
    if (value) options[key] = value === "true";
  }
  const mode = fieldValue(data, "compaction_mode");
  if (mode && mode !== "auto") options.compaction_mode = mode;
  const endpoint = fieldValue(data, "compaction_model_endpoint");
  if (endpoint) options.compaction_model_endpoint = endpoint;
  const effort = fieldValue(data, "reasoning_effort");
  if (effort) options.reasoning_effort = effort;
  return options;
}

export const ModelOptionFields = defineComponent({
  props: {
    endpointList: { type: String, required: true },
    options: Object as PropType<ModelOptions | null>,
    profile: Object as PropType<EndpointProfile | null>,
    editable: Boolean,
    source: { type: String, required: true },
  },
  setup(props) {
    const mode = ref(String(props.options?.compaction_mode ?? "auto"));
    function changeMode(event: Event) {
      const select = event.target as HTMLSelectElement;
      const threshold = select.form?.elements.namedItem("compaction_threshold");
      if (select.value !== "auto" && threshold instanceof HTMLInputElement && !threshold.validity.valid) {
        threshold.value = "";
      }
      mode.value = select.value;
    }
    const inputs = (fields: typeof capacities | typeof sampling | typeof compaction) => fields.map(([name, label, min, max, step]) =>
      h("label", {
        key: name,
        style: name === "compaction_threshold" && mode.value !== "auto" ? { display: "none" } : undefined,
      }, [label, h("input", {
        name, type: "number", min, max, step, readonly: !props.editable,
        defaultValue: props.options?.[name] ?? "", placeholder: name === "compaction_threshold" ? "默认 85%" : name === "payload_fold_percent" ? "默认 10%" : "使用默认",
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
        h("fieldset", { class: "project-agent-config-form" }, [
          h("legend", "上下文压缩"),
          h("label", ["摘要触发时机", h("select", {
            name: "compaction_mode", value: mode.value,
            onChange: changeMode,
          }, [
            h("option", { value: "auto" }, "达到阈值时"),
            h("option", { value: "overflow" }, "仅在请求超限时"),
            h("option", { value: "manual" }, "仅手动压缩"),
          ])]),
          h("p", mode.value === "auto" ? "输入估算与输出预留合计达到窗口阈值，或传输占用达到阈值时尝试压缩。"
            : mode.value === "overflow" ? "仅在提交前发现模型窗口或传输预算不足时尝试压缩。"
            : "请求超限时会停止执行。可在分支面板手动压缩。"),
          ...inputs(compaction),
          h("p", "折叠比例按扣除输出预留后的可用输入预算计算。超额答复转为文件引用，工具参数和结果另保留首尾。模型回读原文需授权并绑定 read_payload。"),
          h("label", ["摘要模型", h("input", {
            name: "compaction_model_endpoint", list: props.endpointList, maxlength: 256,
            defaultValue: options?.compaction_model_endpoint ?? "", placeholder: "跟随对话模型",
          })]),
          h("p", "另选端点后，待压缩的历史将发送到该端点。摘要输出上限留空时，同端点沿用对话预算，其他端点使用各自默认值。"),
        ]),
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
