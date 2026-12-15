import type { ObserverHost, ObserverJson } from "@ghrah/observer-web/host";

export type AbilityKind = "operation" | "skill";
type AbilityKey = {
  package: string;
  version: string;
  member: string;
};
export type AbilityRef = AbilityKey & { kind: AbilityKind; default_binding?: string | null };
export type AbilityRequirement = "conversation_model";
export type AbilityChoice = AbilityRef & {
  description: string;
  requirement: AbilityRequirement | null;
  declarable: boolean;
  bindable: boolean;
};
export type TemplateCursor = { template_id: string; revision: number };
export type TemplateMember = {
  namespace: string;
  name: string;
  member: string;
  type: "operation" | "skill" | "mcp";
  version: string | null;
  ability_type: "kernel" | "external";
};
export type TemplateSummary = TemplateCursor & {
  namespace: string;
  name: string;
  title: string;
  tags: string[];
  deprecated: boolean;
  is_latest: boolean;
  created_at: string;
  archived_at: string | null;
};
export type TemplateContent = {
  title: string;
  description: string;
  icon: string;
  tags: string[];
  deprecated: boolean;
  endpoint_name: string | null;
  model_overrides: ObserverJson | null;
  system_prompt: string;
  max_iterations: number;
  communication_timeout: number;
  window: ObserverJson | null;
  overrides: ObserverJson | null;
  available_members: TemplateMember[];
};
export type Template = TemplateSummary & TemplateContent;
export type MemberSnapshot = {
  template_id: string;
  revision: number;
  is_latest: boolean;
  available_members: TemplateMember[];
};

export function identity(item: TemplateSummary) {
  return item.namespace + "." + item.name;
}

export function memberKey(item: TemplateMember) {
  return JSON.stringify([item.member, item.ability_type, item.version]);
}

function record(value: unknown): Record<string, unknown> {
  if (!value || typeof value !== "object" || Array.isArray(value)) throw new TypeError("模板响应不是对象");
  return value as Record<string, unknown>;
}

function string(value: unknown): string {
  if (typeof value !== "string") throw new TypeError("模板文本字段无效");
  return value;
}

function number(value: unknown): number {
  if (typeof value !== "number" || !Number.isFinite(value)) throw new TypeError("模板数值字段无效");
  return value;
}

function boolean(value: unknown): boolean {
  if (typeof value !== "boolean") throw new TypeError("模板状态字段无效");
  return value;
}

function nullableString(value: unknown): string | null {
  return value === null ? null : string(value);
}

function nullableJson(value: unknown): ObserverJson | null {
  if (value === undefined || value === null) return null;
  return value as ObserverJson;
}

function array<T>(value: unknown, decode: (item: unknown) => T): T[] {
  if (!Array.isArray(value)) throw new TypeError("模板列表字段无效");
  return value.map(decode);
}

function cursor(value: unknown): TemplateCursor {
  const item = record(value);
  return { template_id: string(item.template_id), revision: number(item.revision) };
}

function member(value: unknown): TemplateMember {
  const item = record(value);
  const type = string(item.type);
  const abilityType = string(item.ability_type);
  if (type !== "operation" && type !== "skill" && type !== "mcp") throw new TypeError("模板成员类型无效");
  if (abilityType !== "kernel" && abilityType !== "external") throw new TypeError("模板成员来源无效");
  const version = nullableString(item.version);
  if (abilityType === "kernel" && version !== null) throw new TypeError("内核成员不应携带版本");
  return {
    namespace: string(item.namespace), name: string(item.name), member: string(item.member), type,
    version, ability_type: abilityType,
  };
}

function summary(value: unknown): TemplateSummary {
  const item = record(value);
  const metadata = record(item.metadata);
  return {
    ...cursor(item), namespace: string(metadata.namespace), name: string(metadata.name),
    title: string(metadata.title), tags: array(metadata.tags, string), deprecated: boolean(metadata.deprecated),
    is_latest: boolean(item.is_latest), created_at: string(item.created_at),
    archived_at: nullableString(item.archived_at),
  };
}

function ability(value: unknown): AbilityRef {
  const item = record(value);
  const kind = item.kind === "mcp" ? "operation" : item.kind;
  if (kind !== "operation" && kind !== "skill") throw new TypeError("能力成员类型无效");
  return {
    package: string(item.package), version: string(item.version), member: string(item.member), kind,
    ...(item.default_binding == null ? {} : { default_binding: string(item.default_binding) }),
  };
}

function abilityChoice(value: unknown): AbilityChoice {
  const item = record(value);
  const ref = ability(item);
  const requirement = item.requirement ?? null;
  if (requirement !== null && (ref.kind !== "operation" || requirement !== "conversation_model")) {
    throw new TypeError("能力前置条件无效");
  }
  const declarable = item.declarable === true;
  return {
    ...ref, description: string(item.description), requirement, declarable,
    bindable: item.bindable === undefined ? declarable : item.bindable === true,
  };
}

/** 将 Core 目录里的能力成员转换为模板持久化的成员引用；不支持的包名返回 null。 */
export function choiceMember(choice: AbilityChoice): TemplateMember | null {
  const full = choice.member.startsWith(choice.package + ".") ? choice.member : choice.package + "." + choice.member;
  const parts = full.split(".");
  if (parts.length !== 3 || parts[0] + "." + parts[1] !== choice.package) return null;
  const namespace = parts[0];
  const name = parts[1];
  if (!namespace || !name) return null;
  if (!/^[a-z][a-z0-9_.]*[a-z0-9]$/.test(namespace) || !/^[a-z][a-z0-9_]*$/.test(name)) return null;
  return {
    namespace, name, member: full, type: choice.kind, version: choice.version, ability_type: "external",
  };
}

function template(value: unknown): Template {
  const item = record(value);
  const metadata = record(item.metadata);
  const model = record(item.model);
  const prompt = record(item.prompt);
  const policy = record(item.context_policy);
  return {
    ...summary(item), description: string(metadata.description), icon: string(metadata.icon),
    endpoint_name: nullableString(model.endpoint_name), model_overrides: nullableJson(model.model_overrides),
    system_prompt: string(prompt.system_prompt), max_iterations: number(policy.max_iterations),
    communication_timeout: number(policy.communication_timeout), window: nullableJson(policy.window),
    overrides: nullableJson(policy.overrides), available_members: array(item.available_members, member),
  };
}

function memberSnapshot(value: unknown): MemberSnapshot {
  const item = record(value);
  return {
    ...cursor(item), is_latest: boolean(item.is_latest), available_members: array(item.available_members, member),
  };
}

function page<T, C>(value: unknown, item: (value: unknown) => T, next: (value: unknown) => C) {
  const data = record(value);
  return { items: array(data.items, item), next: data.next_cursor === null ? null : next(data.next_cursor) };
}

async function allPages<T, C>(
  read: (next: C | null) => Promise<{ items: T[]; next: C | null }>,
): Promise<T[]> {
  const items: T[] = [];
  const seen = new Set<string>();
  let cursor: C | null = null;
  do {
    const data = await read(cursor);
    items.push(...data.items);
    cursor = data.next;
    if (cursor !== null) {
      const key = JSON.stringify(cursor);
      if (seen.has(key)) throw new TypeError("分页游标重复");
      seen.add(key);
    }
  } while (cursor !== null);
  return items;
}

export function templatesApi(host: ObserverHost) {
  const call = (action: string, body: ObserverJson, signal: AbortSignal) =>
    host.request("/api/subject/agent-templates/" + action, "POST", { body, signal });
  return {
    list: async (query: string, include_archived: boolean, include_history: boolean, next: TemplateCursor | null, signal: AbortSignal) =>
      page(await call("list", { query, include_archived, include_history, cursor: next }, signal), summary, cursor),
    get: async (ref: TemplateCursor, signal: AbortSignal) =>
      template(await call("get", ref, signal)),
    members: async (ref: TemplateCursor, signal: AbortSignal) =>
      memberSnapshot(await call("members", ref, signal)),
    revisions: (template_id: string, signal: AbortSignal) =>
      allPages<TemplateSummary, TemplateCursor>(async (next) =>
        page(await call("revisions", { template_id, cursor: next }, signal), summary, cursor)),
    create: async (request_id: string, config: TemplateContent & { namespace: string; name: string }, signal: AbortSignal) =>
      template(await call("create", {
        request_id,
        config: {
          metadata: {
            namespace: config.namespace, name: config.name, title: config.title,
            description: config.description, tags: config.tags, deprecated: config.deprecated, icon: config.icon,
          },
          model: { endpoint_name: config.endpoint_name, model_overrides: config.model_overrides },
          prompt: { system_prompt: config.system_prompt },
          context_policy: {
            max_iterations: config.max_iterations, communication_timeout: config.communication_timeout,
            window: config.window, overrides: config.overrides,
          },
          available_members: config.available_members,
        },
      }, signal)),
    update: async (ref: TemplateCursor, config: TemplateContent, signal: AbortSignal) =>
      template(await call("update", {
        template_id: ref.template_id, expected_revision: ref.revision,
        config: {
          title: config.title, description: config.description, tags: config.tags, icon: config.icon,
          deprecated: config.deprecated,
          model: { endpoint_name: config.endpoint_name, model_overrides: config.model_overrides },
          prompt: { system_prompt: config.system_prompt },
          context_policy: {
            max_iterations: config.max_iterations, communication_timeout: config.communication_timeout,
            window: config.window, overrides: config.overrides,
          },
          available_members: config.available_members,
        },
      }, signal)),
    archive: async (ref: TemplateCursor, signal: AbortSignal) =>
      template(await call("archive", { template_id: ref.template_id, expected_revision: ref.revision }, signal)),
    endpoints: (signal: AbortSignal) => allPages<string, string>(async (next) =>
      page(await call("endpoints", { cursor: next }, signal), string, string)),
    choices: (signal: AbortSignal) => allPages<AbilityChoice, AbilityKey>(async (next) =>
      page(await host.request("/api/core/ability/catalog-list", "POST", {
        body: { cursor: next }, signal,
      }), abilityChoice, (value) => {
        const data = record(value);
        return { package: string(data.package), version: string(data.version), member: string(data.member) };
      })),
  };
}

export function errorMessage(error: unknown, fallback: string) {
  const code = error instanceof Error && "code" in error ? error.code : undefined;
  switch (code) {
    case "CONFLICT": return "此模板名称已使用，或模板已经归档。";
    case "REVISION_CONFLICT": return "模板已有更新，请刷新后重试。";
    case "IDEMPOTENCY_CONFLICT": return "上一次创建可能已完成，请刷新模板列表确认。";
    case "INVALID_ARGUMENT": return "模板配置无效，请检查填写的内容。";
    default: return fallback;
  }
}
