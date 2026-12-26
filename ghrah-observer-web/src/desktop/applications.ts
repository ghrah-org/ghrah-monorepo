import { fields, identity, type PublishedNode } from "../directory.ts";

export interface Application {
  readonly entry: string;
  readonly title: string;
  readonly titleEn?: string;
  readonly tabs: boolean;
  readonly files: boolean;
}

/** 新清单必须完整覆盖非原生根。旧快照不能同时提供两套许可。 */
export function readApplications(input: Record<string, unknown>, nodes: readonly PublishedNode[],
  native: ReadonlySet<string>) {
  const roots = nodes.filter(n => !n.parent && !native.has(n.publication));
  const missing = new Set(roots.map(n => n.publication));
  const rows = input.applications;
  if (!Array.isArray(rows)) return null;
  const applications = new Map<string, Application>();
  for (const row of rows) {
    if (!fields(row, ["entry", "title", "titleEn", "tabs", "files"])) return null;
    const { entry, title, tabs, files } = row;
    if (typeof title !== "string" || !title.trim() || typeof tabs !== "boolean" || typeof files !== "boolean") return null;
    const english = row.titleEn;
    if (english !== undefined && (typeof english !== "string" || !english.trim())) return null;
    if (!identity(entry) || !missing.delete(entry)) return null;
    applications.set(entry, { entry, title, ...(english ? { titleEn: english } : {}), tabs, files });
  }
  if (missing.size) return null;
  return { applications, nodes };
}
