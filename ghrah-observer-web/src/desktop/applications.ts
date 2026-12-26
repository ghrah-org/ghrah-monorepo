import { fields, identity, type PublishedNode } from "../directory.ts";

/** 兼容入口不接受来自网络的下载地址，只在旧组合选中时加入当前目录。 */
export const bundled = "@editor";
const local: PublishedNode = {
  id: bundled, publication: bundled, component: "text-editor", module: bundled, owner: bundled, slot: "main",
};

export interface Application {
  readonly entry: string;
  readonly title: string;
  readonly tabs: boolean;
  readonly files: boolean;
}

/** 新清单必须完整覆盖非原生根。旧快照不能同时提供两套许可。 */
export function readApplications(input: Record<string, unknown>, nodes: readonly PublishedNode[],
  native: ReadonlySet<string>) {
  const roots = nodes.filter(n => !n.parent && !native.has(n.publication));
  const missing = new Set(roots.map(n => n.publication));
  const legacy = "editor" in input;
  let rows = input.applications;
  if (legacy) {
    if (typeof input.editor !== "boolean" || "applications" in input) return null;
    function legacyTabs(entry: string) {
      return (Array.isArray(input.surfaces) && input.surfaces.some(s =>
        s?.publication === entry && s?.role === "window/v1"))
        || [input.lenders, input.hosts].some(a => Array.isArray(a) && a.includes(entry));
    }
    rows = [
      ...roots.map(n => ({ entry: n.publication, title: n.component[0]!.toUpperCase() + n.component.slice(1),
        tabs: legacyTabs(n.publication), files: false })),
      ...(input.editor ? [{ entry: bundled, title: "文本编辑器", tabs: true, files: true }] : []),
    ];
  }
  if (!Array.isArray(rows)) return null;
  const applications = new Map<string, Application>();
  for (const row of rows) {
    if (!fields(row, ["entry", "title", "tabs", "files"])) return null;
    const { entry, title, tabs, files } = row;
    if (typeof title !== "string" || !title.trim() || typeof tabs !== "boolean" || typeof files !== "boolean") return null;
    if (entry === bundled) {
      if (!tabs || !files || applications.has(entry) || nodes.some(n => n.component === local.component)) return null;
    } else if (!identity(entry) || !missing.delete(entry)) return null;
    applications.set(entry, { entry, title, tabs, files });
  }
  if (missing.size) return null;
  const inline = applications.has(bundled);
  return { applications, legacy, inline, nodes: inline ? [...nodes, local] : nodes };
}
