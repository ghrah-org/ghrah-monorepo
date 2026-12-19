import type { ObserverJson } from "@ghrah/observer-web/host";
import type { TemplateContent } from "./template-client.ts";

export const optionFields = [
  ["temperature", "温度", 0, 2],
  ["top_p", "Top P", 0, 1],
  ["top_k", "Top K", 1, 2147483647],
  ["max_output_tokens", "最大输出 Token 数", 1, 2147483647],
] as const;

type Config = Record<string, ObserverJson>;
function object(value: ObserverJson | undefined): Config {
  return value && typeof value === "object" && !Array.isArray(value) ? value as Config : {};
}

export function optionValue(source: ObserverJson, key: string) {
  const values = object(source);
  return values[key] ?? (key === "max_output_tokens" ? values.max_tokens : null);
}

/** 只在用户修改上限时合并旧别名，其余未编辑字段保留原值。 */
export function changeOption(source: ObserverJson, key: string, input: string): ObserverJson {
  const next = { ...object(source) };
  if (key === "max_output_tokens") delete next.max_tokens;
  if (input === "") delete next[key];
  else next[key] = Number(input);
  return Object.keys(next).length ? next : null;
}

function present(value: ObserverJson | undefined) {
  return value != null && (typeof value !== "object" || Array.isArray(value) || Object.keys(value).length > 0);
}

/** 页面只做预览，创建准入由服务端按冻结前的精确修订裁定。 */
export function preview(config: Pick<TemplateContent, "model_overrides" | "window" | "overrides" | "path_request"> &
  Partial<Pick<TemplateContent, "max_iterations" | "communication_timeout">>) {
  const model = object(config.model_overrides);
  const options: string[] = [];
  const invalid: string[] = [];
  for (const [key, label, min, max] of optionFields) {
    const value = optionValue(model, key);
    if (value == null) continue;
    if (typeof value !== "number" || !Number.isFinite(value) || value < min || value > max ||
        (min === 1 && !Number.isInteger(value))) invalid.push(key);
    else options.push(label + " " + value);
  }
  if (model.max_tokens != null && model.max_output_tokens != null && model.max_tokens !== model.max_output_tokens) {
    invalid.push("max_tokens 与 max_output_tokens 冲突");
  }
  for (const [key, value] of Object.entries(model)) {
    if (key !== "max_tokens" && !optionFields.some(([name]) => name === key) && present(value)) {
      invalid.push(/^[a-zA-Z_][a-zA-Z_0-9]{0,63}$/.test(key) ? key : "未知扩展");
    }
  }
  const context = object(config.overrides);
  const window = present(config.window);
  const overrides = context.current_time_at != null || context.include_turn_number === true ||
    Object.values(object(context.persistence)).some((value) => value != null);
  const paths = config.path_request ?? [];
  const denied = paths.filter((path) => path.deny);
  const issues = [
    ...invalid.map((key) => "model.model_overrides." + key),
    ...(window ? ["context_policy.window"] : []),
    ...(overrides ? ["context_policy.overrides"] : []),
    ...(denied.length ? ["path_request 里的 " + denied.length + " 条拒绝规则"] : []),
    ...(["max_iterations", "communication_timeout"] as const).filter((key) =>
      Number(config[key]) > Number.MAX_SAFE_INTEGER),
  ];
  return { options, invalid, issues, window, overrides, denied, requested: paths.length - denied.length };
}
