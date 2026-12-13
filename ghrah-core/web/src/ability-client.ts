import type { ObserverHost, ObserverJson } from "@ghrah/observer-web/host";

export type JsonObject = Record<string, ObserverJson>;

export interface ToolRef {
  package: string;
  version: string;
  member: string;
}

export interface Member {
  type: "operation" | "skill";
  data: Record<string, unknown>;
  executable: boolean;
  available: boolean;
  registered: boolean;
  conversation: boolean;
  declarable: boolean;
  managedExecutorRegistered: boolean;
}

export interface PackageVersion {
  host: string;
  effects?: Record<string, string[]>;
  effectsEnabled: boolean;
  version: string;
  origin: "builtin" | "installed" | "component";
  operations: string[];
  skills: string[];
  problem: string | null;
  lock_state: string;
  is_latest: boolean;
  shadowed_builtin: boolean;
}

export interface AbilityHost {
  principal: string;
  kind: "builtin" | "installed" | "component" | "delegated";
  contract?: string;
  online?: boolean;
  published?: number;
  enabled: boolean;
  scope: string[];
}

export function hostName(host: AbilityHost): string {
  if (host.kind === "builtin") return "CoreHost";
  if (host.kind === "installed") return "PackageHost";
  try {
    const identity: unknown = JSON.parse(host.principal);
    if (Array.isArray(identity) && identity.length === 2 && identity[0] === "ghrah"
      && typeof identity[1] === "string") return identity[1];
  } catch { /* 自定义主体直接显示登记标识。 */ }
  return host.principal;
}

export interface PackageGroup {
  full_name: string;
  title: string | null;
  ability_type: "kernel" | "external";
  latest_version: string | null;
  versions: PackageVersion[];
}

export interface VersionProfile {
  members: { key: string; title: string; description: string; mcp: boolean; expose: boolean | null; conversation: boolean }[];
  mcp: { server: string; fetched: string | null; stale: boolean | null; failed: boolean } | null;
  verify: { ok: boolean; code: string; expected: string | null; actual: string | null;
    added: string[]; removed: string[]; changed: string[]; truncated: boolean } | null;
}

export interface Agent {
  agent_id: string;
  name: string;
}

export interface Access {
  allowed: boolean;
  source: "admin" | "template" | null;
  bindings: string[];
  grantable: boolean;
  bindable: boolean;
}

function record(value: unknown): Record<string, unknown> {
  if (value === null || typeof value !== "object" || Array.isArray(value)) {
    throw new TypeError("能力管理记录无效");
  }
  return value as Record<string, unknown>;
}

function text(value: unknown): string {
  if (typeof value !== "string") throw new TypeError("标识或文本无效");
  return value;
}

function nullableText(value: unknown): string | null {
  return value === null ? null : text(value);
}

function strings(value: unknown): string[] {
  if (!Array.isArray(value)) throw new TypeError("能力版本文件列表无效");
  return value.map(text);
}

function profile(value: unknown): VersionProfile {
  const row = record(value);
  const mcp = row.mcp === null ? null : record(row.mcp);
  const verify = row.verify === null ? null : record(row.verify);
  if (!Array.isArray(row.members)) throw new TypeError("能力版本成员无效");
  return {
    members: row.members.map((value) => {
      const member = record(value);
      return {
        key: text(member.key), title: text(member.title), description: text(member.description),
        mcp: member.mcp === true, expose: typeof member.expose === "boolean" ? member.expose : null,
        conversation: member.conversation === true,
      };
    }),
    mcp: mcp && {
      server: text(mcp.server), fetched: nullableText(mcp.fetched_at),
      stale: mcp.stale === null ? null : mcp.stale === true, failed: mcp.has_error === true,
    },
    verify: verify && {
      ok: verify.ok === true, code: text(verify.code), expected: nullableText(verify.package_digest),
      actual: nullableText(verify.actual_digest), added: strings(verify.added),
      removed: strings(verify.removed), changed: strings(verify.changed), truncated: verify.truncated === true,
    },
  };
}

function member(value: unknown): Member {
  const row = record(value);
  if ((row.type !== "operation" && row.type !== "skill")
    || typeof row.executable !== "boolean" || typeof row.available !== "boolean"
    || typeof row.registered !== "boolean") {
    throw new TypeError("能力成员装配状态无效");
  }
  return {
    type: row.type, data: record(row.data), executable: row.executable,
    available: row.available, registered: row.registered, conversation: row.conversation === true,
    declarable: row.declarable === true,
    managedExecutorRegistered: row.managed_executor_registered === true,
  };
}

function version(value: unknown): PackageVersion {
  const row = record(value);
  if ((row.origin !== "builtin" && row.origin !== "installed" && row.origin !== "component") || !Array.isArray(row.operations)
    || !Array.isArray(row.skills) || typeof row.is_latest !== "boolean"
    || typeof row.shadowed_builtin !== "boolean") throw new TypeError("能力版本无效");
  if (row.effects !== undefined && typeof row.effects_enabled !== "boolean") {
    throw new TypeError("缺少副作用许可状态");
  }
  return {
    host: text(row.host),
    effects: row.effects === undefined ? undefined : Object.fromEntries(
      Object.entries(record(row.effects)).map(([member, names]) => [member, strings(names)])),
    effectsEnabled: row.effects_enabled === true,
    version: text(row.version), origin: row.origin, operations: row.operations.map(text),
    skills: row.skills.map(text), problem: row.problem === null ? null : text(row.problem),
    lock_state: text(row.lock_state), is_latest: row.is_latest, shadowed_builtin: row.shadowed_builtin,
  };
}

function group(value: unknown): PackageGroup {
  const row = record(value);
  if ((row.ability_type !== "kernel" && row.ability_type !== "external")
    || !Array.isArray(row.versions)) throw new TypeError("能力包组无效");
  return {
    full_name: text(row.full_name), title: row.title === null ? null : text(row.title),
    ability_type: row.ability_type, latest_version: row.latest_version === null ? null : text(row.latest_version),
    versions: row.versions.map(version),
  };
}

function parseHost(value: unknown): AbilityHost {
  const row = record(value);
  const kind = row.kind;
  if (kind === "builtin" || kind === "installed") {
    return { principal: text(row.principal), kind, enabled: true, scope: [] };
  }
  if ((kind !== "delegated" && kind !== "component") || typeof row.online !== "boolean"
    || typeof row.published !== "number" || !Number.isSafeInteger(row.published) || row.published < 0
    || (kind === "delegated" && typeof row.enabled !== "boolean")) throw new TypeError("宿主状态无效");
  return {
    principal: text(row.principal), kind, contract: text(row.contract), online: row.online, published: row.published,
    enabled: kind === "component" || row.enabled === true,
    scope: kind === "component" ? [] :
      [...strings(row.namespaces).map((name) => name + ".*"), ...strings(row.packages)],
  };
}

function groups(value: unknown) {
  const row = record(value);
  if (row.format !== "ghrah.ability-control.package-groups.v1" || row.scope !== "distribution"
    || typeof row.installed_available !== "boolean" || !Array.isArray(row.groups) || !Array.isArray(row.hosts)) {
    throw new TypeError("能力包组目录无效");
  }
  return { groups: row.groups.map(group), installed: row.installed_available, hosts: row.hosts.map(parseHost) };
}

function agent(value: unknown): Agent {
  const row = record(value);
  return { agent_id: text(row.agent_id), name: text(row.name) };
}

function access(value: unknown): Access {
  const row = record(value);
  if (typeof row.allowed !== "boolean" || typeof row.grantable !== "boolean"
    || typeof row.bindable !== "boolean" || !Array.isArray(row.bindings)
    || (row.source !== null && row.source !== "admin" && row.source !== "template")) {
    throw new TypeError("能力授权状态无效");
  }
  return {
    allowed: row.allowed, source: row.source, bindings: row.bindings.map(text),
    grantable: row.grantable, bindable: row.bindable,
  };
}

function page<T, Cursor>(
  value: unknown, item: (value: unknown) => T, cursor: (value: unknown) => Cursor,
) {
  const row = record(value);
  if (!Array.isArray(row.items)) throw new TypeError("能力管理列表无效");
  return { items: row.items.map(item), next: row.next_cursor === null ? null : cursor(row.next_cursor) };
}

export function abilityClient(host: ObserverHost) {
  const call = (action: string, body: JsonObject, signal: AbortSignal) =>
    host.request(`/api/core/ability/${action}`, "POST", { body, signal });
  return {
    call,
    catalog: async (signal: AbortSignal) => groups(await call("catalog-groups", {}, signal)),
    member: async (ref: ToolRef, signal: AbortSignal) =>
      member(await call("catalog-member", { ref: { ...ref } }, signal)),
    profile: async (packageName: string, version: string, signal: AbortSignal) =>
      profile(await call("catalog-profile", { package: packageName, version }, signal)),
    agents: async (cursor: string | null, signal: AbortSignal) => page(
      await call("agent-list", { cursor }, signal), agent, text,
    ),
    inspect: async (agent_id: string, ref: ToolRef, signal: AbortSignal) =>
      access(await call("ability-inspect", { agent_id, ref: { ...ref } }, signal)),
  };
}

export function memberKey(ref: ToolRef): string {
  return `${ref.package}/${ref.version}/${ref.member}`;
}
