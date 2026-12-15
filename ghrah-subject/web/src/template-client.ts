import type { ObserverHost, ObserverJson } from "@ghrah/observer-web/host";

export type AbilityKind = "operation" | "skill";
type AbilityKey = {
  package: string;
  version: string;
  member: string;
};
export type AbilityRef = AbilityKey & { kind: AbilityKind; default_binding?: string | null };
export type AbilityRequirement = "conversation_model" | "branch_context";
export type AbilityChoice = AbilityRef & {
  description: string;
  requirement: AbilityRequirement | null;
  declarable: boolean;
  bindable: boolean;
};
export type TemplateCursor = { template_id: string; revision: number };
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
  tags: string[];
  deprecated: boolean;
  endpoint_name: string | null;
  system_prompt: string;
  max_iterations: number;
  communication_timeout: number;
  abilities: AbilityRef[];
};
export type Template = TemplateSummary & TemplateContent;

export function identity(item: TemplateSummary) {
  return item.namespace + "." + item.name;
}

export function memberKey(ref: AbilityRef) {
  return JSON.stringify([ref.package, ref.version, ref.member]);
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

function array<T>(value: unknown, decode: (item: unknown) => T): T[] {
  if (!Array.isArray(value)) throw new TypeError("模板列表字段无效");
  return value.map(decode);
}

function cursor(value: unknown): TemplateCursor {
  const item = record(value);
  return { template_id: string(item.template_id), revision: number(item.revision) };
}

function summary(value: unknown): TemplateSummary {
  const item = record(value);
  return {
    ...cursor(item), namespace: string(item.namespace), name: string(item.name),
    title: string(item.title), tags: array(item.tags, string), deprecated: boolean(item.deprecated),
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
  if (requirement !== null && (ref.kind !== "operation" || (requirement !== "conversation_model" && requirement !== "branch_context"))) {
    throw new TypeError("能力前置条件无效");
  }
  const declarable = item.declarable === true;
  return {
    ...ref, description: string(item.description), requirement, declarable,
    bindable: item.bindable === undefined ? declarable : item.bindable === true,
  };
}

function template(value: unknown): Template {
  const item = record(value);
  return {
    ...summary(item), description: string(item.description), endpoint_name: nullableString(item.endpoint_name),
    system_prompt: string(item.system_prompt), max_iterations: number(item.max_iterations),
    communication_timeout: number(item.communication_timeout), abilities: array(item.abilities, ability),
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
    revisions: (template_id: string, signal: AbortSignal) =>
      allPages<TemplateSummary, TemplateCursor>(async (next) =>
        page(await call("revisions", { template_id, cursor: next }, signal), summary, cursor)),
    create: async (request_id: string, config: TemplateContent & { namespace: string; name: string }, signal: AbortSignal) =>
      template(await call("create", { request_id, config }, signal)),
    update: async (ref: TemplateCursor, config: TemplateContent, signal: AbortSignal) =>
      template(await call("update", { template_id: ref.template_id, expected_revision: ref.revision, config }, signal)),
    archive: async (ref: TemplateCursor, signal: AbortSignal) =>
      template(await call("archive", { template_id: ref.template_id, expected_revision: ref.revision }, signal)),
    endpoints: (signal: AbortSignal) => allPages<string, string>(async (next) =>
      page(await call("endpoints", { cursor: next }, signal), string, string)),
    choices: (signal: AbortSignal) => allPages<AbilityChoice, AbilityKey>(async (next) =>
      page(await host.request("/api/subject/project/ability-choices", "POST", {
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
