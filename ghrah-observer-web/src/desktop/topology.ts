import { envelope, fields, identity, type Action, type Snapshot } from "./protocol.ts";

export interface Location {
  readonly parent: string;
  readonly slot: "tabs" | "content";
}

export type Operation =
  | { action: Action | "newWindow" | "newTab"; target: string }
  | { action: "split"; target: string; source: Location }
  | { action: "move"; target: string; source: Location | null; destination: Location; before: string | null };

export interface Content {
  readonly id: string;
  readonly number: number;
  readonly source: Location | null;
}

export interface DesktopWindow {
  readonly entry: string;
  readonly id: string;
  readonly single: boolean;
  readonly tabs: readonly Content[];
}

export interface Instance {
  readonly id: string;
  readonly entry: string;
  readonly windows: readonly DesktopWindow[];
  readonly contents: readonly Content[];
}

export interface DesktopSnapshot extends Omit<Snapshot, "apps"> {
  readonly desktop: string;
  readonly windows: readonly DesktopWindow[];
  readonly apps: readonly Instance[];
}

type Owner = { id: string; entry: string; windows: DesktopWindow[]; contents: Content[] };
type Surface = { owner: Owner; role: "window/v1" | "single-window/v1" | "content/v1" };

function owners(items: unknown[], entries: Set<string>, ids: Set<string>) {
  const apps = new Map<string, Owner>();
  for (const app of items) {
    if (!fields(app, ["entry", "id"]) || typeof app.entry !== "string" || !entries.delete(app.entry)
      || !identity(app.id) || ids.has(app.id)) return null;
    ids.add(app.id);
    apps.set(app.id, { id: app.id, entry: app.entry, windows: [], contents: [] });
  }
  return apps;
}

function surfacesOf(items: unknown[], apps: Map<string, Owner>, ids: Set<string>) {
  const surfaces = new Map<string, Surface>();
  for (const item of items) {
    if (!fields(item, ["id", "owner", "role", "publication"]) || !identity(item.id)
      || ids.has(item.id) || !identity(item.owner)) return null;
    const owner = apps.get(item.owner);
    const role = item.role;
    if (!owner || owner.entry !== item.publication
      || (role !== "window/v1" && role !== "single-window/v1" && role !== "content/v1")) return null;
    ids.add(item.id);
    surfaces.set(item.id, { owner, role });
  }
  return surfaces;
}

// 每种父角色仅声明一个槽。窗口只在桌面顶层，内容只在同一实例的窗口或暂未挂载。
function attachments(slots: unknown[], root: string, surfaces: Map<string, Surface>) {
  const children = new Map<string, string[]>();
  const locations = new Map<string, Location | null>();
  for (const row of slots) {
    if (!fields(row, ["parent", "slot", "children"]) || !identity(row.parent)
      || children.has(row.parent) || !Array.isArray(row.children)) return null;
    const parent = surfaces.get(row.parent);
    const top = row.parent === root;
    if (!top && (!parent || parent.role === "content/v1")) return null;
    const slot = parent?.role === "single-window/v1" ? "content" : "tabs";
    if (row.slot !== (top ? "main" : slot)) return null;
    for (const id of row.children) {
      const child = surfaces.get(id);
      if (!child || locations.has(id) || top === (child.role === "content/v1")) return null;
      if (!top && child.owner !== parent?.owner) return null;
      locations.set(id, top ? null : { parent: row.parent, slot });
    }
    children.set(row.parent, row.children);
  }
  return { children, locations };
}

/** 先验证整个快照，再派生窗口、标签与未挂载内容。几何和焦点不随结构快照传输。 */
export function decodeTopology(data: string): DesktopSnapshot | null {
  const decoded = envelope(data, 2);
  if (!decoded) return null;
  const { desktop, surfaces, slots } = decoded.input;
  if (!identity(desktop) || !Array.isArray(surfaces) || !Array.isArray(slots)) return null;
  const ids = new Set([desktop]);
  const apps = owners(decoded.apps, decoded.entries, ids);
  if (!apps) return null;
  const items = surfacesOf(surfaces, apps, ids);
  if (!items) return null;
  const tree = attachments(slots, desktop, items);
  if (!tree) return null;
  const contents = new Map<string, Content>();
  for (const [id, { owner, role }] of items) {
    if (role !== "content/v1") {
      if (!tree.locations.has(id)) return null;
      continue;
    }
    const content = { id, number: owner.contents.length + 1, source: tree.locations.get(id) ?? null };
    contents.set(id, content);
    owner.contents.push(content);
  }
  const windows: DesktopWindow[] = [];
  for (const id of tree.children.get(desktop) ?? []) {
    const { role, owner } = items.get(id)!;
    const tabs = (tree.children.get(id) ?? []).map(key => contents.get(key)!);
    const single = role === "single-window/v1";
    if (single && tabs.length !== 1) return null;
    const win = { id, entry: owner.entry, single, tabs };
    windows.push(win);
    owner.windows.push(win);
  }
  return { ...decoded.base, desktop, windows, apps: Array.from(apps.values()) };
}
