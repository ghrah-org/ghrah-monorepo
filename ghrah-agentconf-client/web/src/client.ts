import type { ObserverHost, ObserverJson } from "@ghrah/observer-web/host";

export type JsonObject = { readonly [key: string]: ObserverJson };

export interface Provider {
  id: string;
  revision: number;
  name: string;
  name_truncated?: true;
  provider_type: string;
  provider_type_truncated?: true;
  base_url: string;
  api_key_configured: boolean;
  connection_options?: JsonObject | null;
}

export interface Endpoint {
  id: string;
  revision: number;
  name: string;
  name_truncated?: true;
  provider_id: string;
  provider_name: string;
  model_name: string;
  model_type: string;
  api_format: string;
  capabilities_key: string | null;
}

export interface Profile {
  model_key: string;
  display_name: string;
  model_type: string;
  origin: string;
  capabilities?: JsonObject;
}

export interface Resolved {
  provider_name: string;
  base_url: string;
  api_key_configured: boolean;
  model_name: string;
  api_format: string;
  capabilities: JsonObject;
  capability_sources: Record<string, string>;
}

export interface Page<T> {
  items: T[];
  next_cursor: string | null;
}

export function configApi(host: ObserverHost) {
  async function call<T>(action: string, body: JsonObject, signal: AbortSignal): Promise<T> {
    return await host.request("/api/agentconf/" + action, "POST", { body, signal }) as T;
  }

  async function all<T>(action: string, body: JsonObject, signal: AbortSignal): Promise<T[]> {
    const rows = [];
    const seen = new Set<string>();
    let cursor: string | null = null;
    do {
      const result: Page<T> = await call(action, { ...body, cursor }, signal);
      rows.push(...result.items);
      cursor = result.next_cursor;
      if (cursor !== null) {
        if (seen.has(cursor)) throw new Error("分页游标重复");
        seen.add(cursor);
      }
    } while (cursor !== null);
    return rows;
  }

  return { call, all };
}

export function errorCode(failure: unknown) {
  return failure instanceof Error && "code" in failure ? failure.code : undefined;
}

export function explain(failure: unknown) {
  switch (errorCode(failure)) {
    case "MIGRATION_REQUIRED": return "这个库需要先用 agentconf migrate prepare/apply 迁移，之后才能编辑。";
    case "REVISION_CONFLICT": return "记录已经变化。请重新读取当前配置后再试。";
    case "RESOURCE_IN_USE": return "这条记录仍被引用。";
    case "CONFLICT": return "已经有同名记录，或关联配置无效。";
    case "NOT_FOUND": return "这条配置已不存在。请刷新列表。";
    case "INVALID_ARGUMENT": return "请检查名称、地址、认证和连接选项。";
    case "ACCESS_DENIED": return "当前入口没有此操作的许可。";
    case "STORAGE_UNAVAILABLE": return "Agentconf 配置库暂时不可用。";
    case "ROUTE_UNAVAILABLE": return "此操作入口暂不可用，或发行版尚未开放该动作。";
    default: return "操作未确认。请刷新后核对配置。";
  }
}
