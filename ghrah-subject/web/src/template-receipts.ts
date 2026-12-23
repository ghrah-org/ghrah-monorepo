import type { Template, TemplateContent, TemplateCursor, templatesApi } from "./template-client.ts";

type Api = ReturnType<typeof templatesApi>;

function noEffect(error: unknown) {
  return error instanceof Error && "effect" in error &&
    (error.effect === "PROVIDER_REPORTED_NO_EFFECT" || error.effect === "NOT_DISPATCHED");
}

function unconfirmed(error: unknown) {
  if (error instanceof Error && "effect" in error && error.effect === "PROVIDER_REPORTED_EFFECT") {
    return error;
  }
  return new Error("写入结果尚未确认", { cause: error });
}

/** 写入后连接断开时只查原模板，不重发归档。 */
export async function archiveTemplate(api: Api, ref: TemplateCursor, signal: AbortSignal) {
  try {
    return await api.archive(ref, signal);
  } catch (error) {
    if (signal.aborted || noEffect(error)) throw error;
    const current = await api.get({ template_id: ref.template_id }, signal).catch(() => null);
    if (current?.archived_at) return current;
    throw unconfirmed(error);
  }
}

function canonical(value: unknown): string {
  return JSON.stringify(value, (_, item) => {
    if (!item || typeof item !== "object" || Array.isArray(item)) return item;
    return Object.fromEntries(Object.keys(item).sort().map((key) => [key, item[key]]));
  });
}

/** 只比较编辑器提交的字段。成员顺序和标签由服务端规范化，嵌套配置保留数组顺序。 */
function matches(current: Template, patch: TemplateContent) {
  const { tags, available_members, ...fields } = patch;
  return (Object.keys(fields) as (keyof typeof fields)[]).every((key) =>
    canonical(fields[key]) === canonical(current[key])) &&
    canonical([...new Set(tags)].sort()) === canonical([...current.tags].sort()) &&
    canonical(available_members.map(canonical).sort()) === canonical(current.available_members.map(canonical).sort());
}

export async function updateTemplate(api: Api, ref: TemplateCursor, patch: TemplateContent, signal: AbortSignal) {
  try {
    return await api.update(ref, patch, signal);
  } catch (error) {
    const conflict = error instanceof Error && "code" in error && error.code === "REVISION_CONFLICT";
    if (signal.aborted || (!conflict && noEffect(error))) throw error;
    const current = await api.get({ template_id: ref.template_id }, signal).catch(() => null);
    if (current && current.revision === ref.revision + 1 && matches(current, patch)) return current;
    if (current && (current.revision !== ref.revision || current.archived_at)) {
      throw Object.assign(new Error("模板已有更改"), { code: "REVISION_CONFLICT" });
    }
    throw unconfirmed(error);
  }
}
