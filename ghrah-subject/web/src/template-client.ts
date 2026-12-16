import type { ObserverHost, ObserverJson } from "@ghrah/observer-web/host";

export type MemberType = "operation" | "skill" | "mcp";
export type TemplateCursor = { template_id: string; revision: number };
export type TemplateMember = {
  namespace: string;
  name: string;
  member: string;
  type: MemberType;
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
export type OptionMember = { key: string; member: string; type: MemberType; description: string };
export type OptionVersion = {
  key: string;
  label: string;
  recorded_version: string | null;
  is_latest: boolean;
  selectable: boolean;
  problem: string | null;
  operations: OptionMember[];
  skills: OptionMember[];
};
export type TemplatePackageOptions = {
  namespace: string;
  name: string;
  full_name: string;
  title: string;
  ability_type: "kernel" | "external";
  versions: OptionVersion[];
};

export const MEMBER_OPTIONS_FORMAT = "ghrah.agent-template-member-options.v1";

export function identity(item: TemplateSummary) {
  return item.namespace + "." + item.name;
}

export function memberKey(item: TemplateMember) {
  return JSON.stringify([item.member, item.ability_type, item.version]);
}

export function packageName(item: Pick<TemplateMember, "namespace" | "name">) {
  return item.namespace + "." + item.name;
}

/** 按成员全名去重；模板成员身份不随目录里的重复记录或展示来源变化。 */
export function distinctOptionMembers(items: OptionMember[]): OptionMember[] {
  const seen = new Set<string>();
  return items.filter((item) => {
    if (seen.has(item.member)) return false;
    seen.add(item.member);
    return true;
  });
}

/** 保存快照前按成员全名去重，同一成员只保留首次出现的选择。 */
export function distinctMembers(items: TemplateMember[]): TemplateMember[] {
  const seen = new Set<string>();
  return items.filter((item) => {
    if (seen.has(item.member)) return false;
    seen.add(item.member);
    return true;
  });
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

function memberType(value: unknown): MemberType {
  if (value !== "operation" && value !== "skill" && value !== "mcp") throw new TypeError("模板成员类型无效");
  return value;
}

function member(value: unknown): TemplateMember {
  const item = record(value);
  const abilityType = string(item.ability_type);
  if (abilityType !== "kernel" && abilityType !== "external") throw new TypeError("模板成员来源无效");
  const version = nullableString(item.version);
  if (abilityType === "kernel" && version !== null) throw new TypeError("内核成员不应携带版本");
  if (abilityType === "external" && version === null) throw new TypeError("外部成员必须指定版本");
  return {
    namespace: string(item.namespace), name: string(item.name), member: string(item.member), type: memberType(item.type),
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

function optionMember(value: unknown): OptionMember {
  const item = record(value);
  const type = memberType(item.type);
  const key = string(item.key);
  const full = string(item.member);
  const description = string(item.description);
  if (!key || full.split(".").length !== 3 || !full.endsWith("." + key)) throw new TypeError("能力成员选项无效");
  return { key, member: full, type, description };
}

function optionVersion(value: unknown): OptionVersion {
  const item = record(value);
  const key = string(item.key);
  const label = string(item.label);
  const recorded = nullableString(item.recorded_version);
  const problem = nullableString(item.problem);
  const selectable = boolean(item.selectable);
  const operations = array(item.operations, optionMember);
  const skills = array(item.skills, optionMember);
  if (!key || !label || (selectable && problem !== null) || (selectable && operations.length + skills.length === 0)) {
    throw new TypeError("能力版本选项无效");
  }
  if (key === "builtin") {
    if (recorded !== null || operations.some((row) => row.type === "skill") || skills.some((row) => row.type !== "skill")) {
      throw new TypeError("内核版本选项无效");
    }
  } else if (recorded !== key || [...operations, ...skills].some((row) => row.type === "skill")) {
    // 外部技能位于 skills；operation/mcp 位于 operations，均由服务端按版本分组。
    if (recorded !== key) throw new TypeError("外部版本选项无效");
  } else if (skills.some((row) => row.type !== "skill")) {
    throw new TypeError("技能成员类型无效");
  }
  return {
    key, label, recorded_version: recorded, is_latest: boolean(item.is_latest), selectable, problem, operations, skills,
  };
}

function optionPackage(value: unknown): TemplatePackageOptions {
  const item = record(value);
  const namespace = string(item.namespace);
  const name = string(item.name);
  const fullName = string(item.full_name);
  const abilityType = string(item.ability_type);
  if (!namespace || !name || fullName !== namespace + "." + name) throw new TypeError("能力包身份无效");
  if (abilityType !== "kernel" && abilityType !== "external") throw new TypeError("能力包来源无效");
  const versions = array(item.versions, optionVersion);
  if (versions.length === 0) throw new TypeError("能力包没有版本选项");
  if (abilityType === "kernel") {
    const builtin = versions[0];
    if (!builtin || versions.length !== 1 || builtin.key !== "builtin" || builtin.recorded_version !== null) {
      throw new TypeError("内核能力包版本无效");
    }
  } else if (versions.some((row) => row.key === "builtin" || row.recorded_version !== row.key)) {
    throw new TypeError("外部能力包版本无效");
  }
  for (const version of versions) {
    for (const row of [...version.operations, ...version.skills]) {
      const parts = row.member.split(".");
      if (parts[0] + "." + parts[1] !== fullName) throw new TypeError("能力成员不属于当前能力包");
    }
    if (version.operations.some((row) => row.type === "skill") || version.skills.some((row) => row.type !== "skill")) {
      throw new TypeError("能力成员分组无效");
    }
  }
  return {
    namespace, name, full_name: fullName, title: string(item.title), ability_type: abilityType, versions,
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
    /** 只经过 Subject 读取模板专属的包、版本和成员选项；不直连 Core 目录。 */
    memberOptions: (signal: AbortSignal) => allPages<TemplatePackageOptions, string>(async (next) => {
      const data = record(await call("member-options", next === null ? {} : { cursor: next }, signal));
      if (data.format !== MEMBER_OPTIONS_FORMAT) throw new TypeError("成员选项响应格式无效");
      return page(data, optionPackage, (value) => {
        const marker = string(value);
        if (!marker) throw new TypeError("成员选项分页游标无效");
        return marker;
      });
    }),
  };
}

export function errorMessage(error: unknown, fallback: string) {
  const code = error instanceof Error && "code" in error ? error.code : undefined;
  switch (code) {
    case "CONFLICT": return "此模板名称已使用，或模板已经归档。";
    case "REVISION_CONFLICT": return "模板已有更新，请刷新后重试。";
    case "IDEMPOTENCY_CONFLICT": return "上一次创建可能已完成，请刷新模板列表确认。";
    case "TEMPLATE_VERSION_CONFLICT": return "同一能力包只能选择一个版本，请移除重复选择。";
    case "MEMBER_UNAVAILABLE": return "模板引用的成员当前不可用，请重新选择。";
    case "INVALID_ARGUMENT": return "模板配置无效，请检查填写的内容。";
    default: return fallback;
  }
}
