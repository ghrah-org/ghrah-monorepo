import { h } from "vue";
import type { JsonObject } from "./client.ts";
import { input } from "./forms.ts";
import { parseConnectionOptions } from "./option-merge.ts";

interface Binding {
  target: string;
  name: string;
  value_template: string;
}

interface Auth {
  mode: string;
  provider_id?: string | null;
  provider_name?: string | null;
  binding_mode?: string | null;
  binding?: Binding | null;
  key_configured?: boolean;
  reference_configured?: boolean;
}

interface Settings {
  url_origin?: string;
  command_configured?: boolean;
  cwd_configured?: boolean;
  args?: string[] | null;
  env?: JsonObject | null;
  headers?: JsonObject | null;
  options?: JsonObject | null;
  connect_timeout?: number | null;
  protocol_version_hint?: string | null;
}

export interface McpIdentity {
  id: string;
  name: string;
  revision: number;
  name_truncated?: true;
}

export interface McpProvider extends McpIdentity {
  vendor: string | null;
  vendor_truncated?: true;
  api_key_configured: boolean;
  default_binding: Binding | null;
  default_binding_truncated?: true;
}

export interface McpServer extends McpIdentity {
  transport: string;
  auth: Auth;
  settings?: Settings;
}

export type McpRow = McpProvider | McpServer;

interface BindingDraft {
  target: string;
  bindingName: string;
  template: string;
}

interface ProviderDraft extends BindingDraft {
  kind: "mcp-provider";
  name: string;
  vendor: string;
  clearVendor: boolean;
  key: string;
  clearKey: boolean;
  useBinding: boolean;
  editBinding: boolean;
}

interface ServerDraft extends BindingDraft {
  kind: "mcp-server";
  name: string;
  transportChoice: string;
  customTransport: string;
  url: string;
  headers: string;
  command: string;
  args: string;
  env: string;
  cwd: string;
  clearCwd: boolean;
  timeout: string;
  protocolHint: string;
  options: string;
  authMode: string;
  providerId: string;
  bindingMode: string;
  reference: string;
}

export type McpDraft = ProviderDraft | ServerDraft;

export const transports = [
  ["streamable_http", "Streamable HTTP"], ["stdio", "stdio"], ["custom", "自定义"],
] as const;
const targets = [["http_header", "HTTP 请求头"], ["stdio_env", "stdio 环境变量"]] as const;
const authModes = [
  ["none", "无认证"], ["inline", "随连接保存"], ["provider", "共享认证"], ["external", "外部凭据"],
] as const;

export function authLabel(mode: string) {
  return authModes.find(([value]) => value === mode)?.[1] ?? mode;
}

function bindingDraft(binding?: Binding | null): BindingDraft {
  return {
    target: binding?.target ?? "http_header", bindingName: binding?.name ?? "Authorization",
    template: binding?.value_template ?? "Bearer {{auth}}",
  };
}

export function providerDraft(row?: McpProvider): ProviderDraft {
  return {
    kind: "mcp-provider", name: row?.name_truncated ? "" : row?.name ?? "",
    vendor: row?.vendor_truncated ? "" : row?.vendor ?? "", clearVendor: false, key: "", clearKey: false,
    useBinding: !!row?.default_binding, editBinding: !row?.default_binding_truncated,
    ...bindingDraft(row?.default_binding),
  };
}

function jsonText(value: JsonObject | string[] | null | undefined, fallback: string) {
  return value === undefined ? fallback : value === null ? "" : JSON.stringify(value, null, 2);
}

export function serverDraft(row?: McpServer): ServerDraft {
  const transport = row?.transport ?? "streamable_http";
  const custom = transport !== "streamable_http" && transport !== "stdio";
  const settings = row?.settings;
  return {
    kind: "mcp-server", name: row?.name_truncated ? "" : row?.name ?? "",
    transportChoice: custom ? "custom" : transport, customTransport: custom ? transport : "",
    url: "", headers: jsonText(settings?.headers, "{}"), command: "", args: jsonText(settings?.args, "[]"),
    env: jsonText(settings?.env, "{}"), cwd: "", clearCwd: false,
    timeout: String(settings?.connect_timeout ?? ""), protocolHint: settings?.protocol_version_hint ?? "",
    options: jsonText(settings?.options, "{}"), authMode: row?.auth.mode ?? "none",
    providerId: row?.auth.provider_id ?? "", bindingMode: row?.auth.binding_mode ?? "inherit",
    reference: "", ...bindingDraft(row?.auth.binding),
  };
}

function binding(draft: BindingDraft): JsonObject {
  return { target: draft.target, name: draft.bindingName, value_template: draft.template };
}

function providerPatch(draft: ProviderDraft, original: ProviderDraft | null): JsonObject {
  const updates: Record<string, JsonObject[string]> = {};
  if (draft.name !== original?.name) updates.name = draft.name;
  if (draft.clearVendor || draft.vendor !== original?.vendor) updates.vendor = draft.clearVendor ? null : draft.vendor || null;
  if (draft.clearKey) updates.api_key = null;
  else if (draft.key) updates.api_key = draft.key;
  const target = draft.useBinding ? binding(draft) : null;
  const previous = original?.useBinding ? binding(original) : null;
  if (draft.editBinding && (original?.editBinding === false || JSON.stringify(target) !== JSON.stringify(previous))) {
    updates.default_binding = target;
  }
  return updates;
}

function transport(draft: ServerDraft) {
  return draft.transportChoice === "custom" ? draft.customTransport : draft.transportChoice;
}

function arrayOptions(text: string): string[] {
  try {
    const args: unknown = JSON.parse(text || "[]");
    if (Array.isArray(args) && args.every((item) => typeof item === "string")) return args;
  } catch {
    // 解析器的错误可能包含进程参数。
  }
  throw new Error("进程参数必须是只含字符串的 JSON 数组。");
}

function serverSettings(draft: ServerDraft, original: ServerDraft | null): JsonObject | undefined {
  const fields: Record<string, JsonObject[string]> = {};
  if (draft.transportChoice === "custom") {
    return draft.options === original?.options ? undefined : parseConnectionOptions(draft.options || "{}");
  }
  if (draft.transportChoice === "streamable_http") {
    if (draft.url) fields.url = draft.url.trim();
    if (draft.headers !== original?.headers) fields.headers = parseConnectionOptions(draft.headers || "{}");
    if (draft.protocolHint !== original?.protocolHint) fields.protocol_version_hint = draft.protocolHint || null;
  } else {
    if (draft.command) fields.command = draft.command;
    if (draft.args !== original?.args) fields.args = arrayOptions(draft.args);
    if (draft.env !== original?.env) fields.env = parseConnectionOptions(draft.env || "{}");
    if (draft.clearCwd) fields.cwd = null;
    else if (draft.cwd) fields.cwd = draft.cwd;
  }
  if (draft.timeout !== original?.timeout) {
    const timeout = draft.timeout.trim() ? Number(draft.timeout) : null;
    if (timeout !== null && (!Number.isFinite(timeout) || timeout <= 0)) {
      throw new Error("连接超时必须是大于零的秒数。");
    }
    fields.connect_timeout = timeout;
  }
  return Object.keys(fields).length ? fields : undefined;
}

function serverAuth(draft: ServerDraft): JsonObject {
  const mode = draft.authMode;
  if (mode === "provider") {
    const provider = { mode, provider_id: draft.providerId, binding_mode: draft.bindingMode };
    return draft.bindingMode === "override" ? { ...provider, binding: binding(draft) } : provider;
  }
  if (mode === "external") {
    const external = { mode, binding: binding(draft) };
    return draft.reference ? { ...external, reference: draft.reference } : external;
  }
  return { mode };
}

function serverPatch(draft: ServerDraft, original: ServerDraft | null): JsonObject {
  const updates: Record<string, JsonObject[string]> = {};
  const selected = transport(draft);
  const changedTransport = !original || selected !== transport(original);
  if (draft.name !== original?.name) updates.name = draft.name;
  if (changedTransport) updates.transport = selected;
  const settings = serverSettings(draft, changedTransport ? null : original);
  if (settings !== undefined || changedTransport) updates.settings = settings ?? {};
  const auth = serverAuth(draft);
  if (!original || JSON.stringify(auth) !== JSON.stringify(serverAuth(original))) updates.auth = auth;
  return updates;
}

export function mcpChanges(draft: McpDraft, original: McpDraft | null): JsonObject {
  if (draft.kind === "mcp-provider") return providerPatch(draft, original?.kind === draft.kind ? original : null);
  return serverPatch(draft, original?.kind === draft.kind ? original : null);
}

export function select(label: string, value: string, choices: ReadonlyArray<readonly [string, string]>,
  onChange: (value: string) => void, required = false, disabled = false) {
  return h("label", { class: "connections-field" }, [label, h("select", {
    value, required, disabled, onChange: (event: Event) => onChange((event.target as HTMLSelectElement).value),
  }, choices.map(([key, text]) => h("option", { key, value: key }, text)))]);
}

function check(label: string, value: boolean, onChange: (value: boolean) => void) {
  return h("label", { class: "connections-check" }, [h("input", {
    type: "checkbox", checked: value, onChange: (event: Event) => onChange((event.target as HTMLInputElement).checked),
  }), label]);
}

function jsonField(label: string, value: string, onInput: (value: string) => void) {
  return h("label", { class: "connections-field" }, [label, h("textarea", {
    value, rows: 4, onInput: (event: Event) => onInput((event.target as HTMLTextAreaElement).value),
  }), h("small", "使用 JSON。********** 保留同一位置原值，留空的超大旧配置可继续保留。")]);
}

function bindingFields(draft: BindingDraft) {
  return [
    select("绑定位置", draft.target, targets, (value) => { draft.target = value; }),
    input("绑定名称", draft.bindingName, (value) => { draft.bindingName = value; }, { required: true }),
    input("绑定模板", draft.template, (value) => { draft.template = value; }, { required: true }),
    h("small", { class: "connections-note" }, "绑定模板须有一个 {{auth}}，例如 Bearer {{auth}}。"),
  ];
}

function providerFields(draft: ProviderDraft, row: McpProvider | null) {
  return [
    input("供应方", draft.vendor, (value) => { draft.vendor = value; }, {
      disabled: draft.clearVendor, placeholder: row?.vendor_truncated ? "留空保留原供应方" : undefined,
    }),
    row?.vendor_truncated && check("清除供应方", draft.clearVendor, (value) => { draft.clearVendor = value; }),
    input("密钥", draft.key, (value) => { draft.key = value; }, {
      type: "password", disabled: draft.clearKey, placeholder: row?.api_key_configured ? "留空保留原密钥" : "",
    }),
    row?.api_key_configured && check("清除密钥", draft.clearKey, (value) => { draft.clearKey = value; }),
    row?.default_binding_truncated && check("修改过大的旧默认绑定", draft.editBinding,
      (value) => { draft.editBinding = value; }),
    draft.editBinding && check("配置默认绑定", draft.useBinding, (value) => { draft.useBinding = value; }),
    ...(draft.editBinding && draft.useBinding ? bindingFields(draft) : []),
  ];
}

function connectionFields(draft: ServerDraft, row: McpServer | null) {
  const sameTransport = row?.transport === transport(draft);
  const settings = sameTransport ? row?.settings : undefined;
  if (draft.transportChoice === "streamable_http") return [
    input("MCP 地址", draft.url, (value) => { draft.url = value; }, {
      type: "url", required: !sameTransport, placeholder: settings?.url_origin ? "留空保留完整地址" : "",
    }),
    settings?.url_origin && h("small", { class: "connections-note" }, "已配置地址来源 " + settings.url_origin),
    jsonField("请求头", draft.headers, (value) => { draft.headers = value; }),
    input("协议版本提示", draft.protocolHint, (value) => { draft.protocolHint = value; }),
  ];
  if (draft.transportChoice === "stdio") return [
    input("进程命令", draft.command, (value) => { draft.command = value; }, {
      required: !sameTransport, placeholder: settings?.command_configured ? "留空保留原命令" : "",
    }),
    jsonField("进程参数", draft.args, (value) => { draft.args = value; }),
    jsonField("环境变量", draft.env, (value) => { draft.env = value; }),
    input("工作目录", draft.cwd, (value) => { draft.cwd = value; }, {
      disabled: draft.clearCwd, placeholder: settings?.cwd_configured ? "留空保留原工作目录" : "",
    }),
    settings?.cwd_configured && check("清除工作目录", draft.clearCwd, (value) => { draft.clearCwd = value; }),
  ];
  return [
    input("自定义传输", draft.customTransport, (value) => { draft.customTransport = value; }, { required: true }),
    jsonField("连接选项", draft.options, (value) => { draft.options = value; }),
  ];
}

function authFields(draft: ServerDraft, row: McpServer | null, providers: McpProvider[], providerStatus: string) {
  const entries = [
    select("认证方式", draft.authMode, authModes, (value) => { draft.authMode = value; }),
  ];
  if (draft.authMode === "provider") {
    const choices = providers.map((item) => [item.id, item.name] as const);
    const current = row?.auth.provider_id;
    if (current && !providers.some((item) => item.id === current)) choices.unshift([current, "当前提供商"]);
    entries.push(
      select("MCP 提供商", draft.providerId, [["", "请选择"], ...choices],
        (value) => { draft.providerId = value; }, true, !!providerStatus),
      select("绑定方式", draft.bindingMode, [["inherit", "继承默认绑定"], ["override", "覆盖默认绑定"]],
        (value) => { draft.bindingMode = value; }),
    );
  }
  if (draft.authMode === "external") entries.push(input("凭据引用", draft.reference,
    (value) => { draft.reference = value; }, {
      type: "password", required: !row?.auth.reference_configured,
      placeholder: row?.auth.reference_configured ? "留空保留原引用" : "",
    }));
  if (draft.authMode === "external" || (draft.authMode === "provider" && draft.bindingMode === "override")) {
    entries.push(...bindingFields(draft));
  }
  return entries;
}

export function mcpFields(draft: McpDraft, row: McpRow | null, providers: McpProvider[], providerStatus: string) {
  const name = input("名称", draft.name, (value) => { draft.name = value; }, {
    required: !row?.name_truncated, placeholder: row?.name_truncated ? "输入新名称" : undefined,
  });
  if (draft.kind === "mcp-provider") {
    return [name, ...providerFields(draft, row && "vendor" in row ? row : null)];
  }
  const server = row && "transport" in row ? row : null;
  return [
    name,
    select("传输方式", draft.transportChoice, transports, (value) => {
      draft.transportChoice = value;
      if (value === "stdio" && draft.target === "http_header") draft.target = "stdio_env";
      if (value === "streamable_http" && draft.target === "stdio_env") draft.target = "http_header";
    }),
    ...connectionFields(draft, server),
    draft.transportChoice !== "custom" && input("连接超时（秒）", draft.timeout, (value) => { draft.timeout = value; }),
    ...authFields(draft, server, providers, providerStatus),
    draft.authMode === "provider" && providerStatus && h("p", { role: "status" }, providerStatus),
  ];
}
