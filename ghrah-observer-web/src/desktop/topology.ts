import { readSessions, type NativeSession } from "./native.ts";
import { bundled, readApplications, type Application } from "./applications.ts";
import { envelope, fields, identity, type Action, type Snapshot } from "./protocol.ts";

export interface Location {
  readonly parent: string;
  readonly slot: "tabs" | "content";
}

export interface Loan {
  readonly surface: string;
  readonly binding: string;
  readonly destination: { parent: string; slot: "guest" };
  readonly origin: Location | null;
}

export type Operation =
  | { action: "lend"; target: string; source: Location; destination: Loan["destination"]; expectedOccupant: null }
  | { action: "return"; target: string; binding: string }
  | { action: Action | "newWindow" | "newTab"; target: string }
  | { action: "split"; target: string; source: Location }
  | { action: "move"; target: string; source: Location | null; destination: Location; before: string | null };

/** 关联号和版本仅由本次会话给出，构件参数不能覆盖它们。 */
export function encodeCommand(
  snapshot: Pick<DesktopSnapshot, "desktop" | "catalog" | "revision">,
  request: number, operation: Operation,
): string {
  const { desktop, catalog, revision } = snapshot;
  return JSON.stringify({ ...operation, desktop, catalog, revision, request });
}

export interface Content {
  readonly id: string;
  readonly number: number;
  readonly loan?: Loan;
  readonly source: Location | null;
}

export interface DesktopWindow {
  readonly entry: string;
  readonly id: string;
  readonly native: boolean;
  readonly single: boolean;
  readonly guest?: Loan;
  readonly tabs: readonly Content[];
}

export interface Instance {
  readonly session?: NativeSession;
  readonly id: string;
  readonly entry: string;
  readonly native: boolean;
  readonly windows: readonly DesktopWindow[];
  readonly contents: readonly Content[];
}

export interface DesktopSnapshot extends Snapshot {
  readonly launchFailed?: string;
  readonly programs: readonly { key: string; title: string }[];
  readonly desktop: string;
  readonly applications: ReadonlyMap<string, Application>;
  readonly lenders: readonly string[];
  readonly hosts: readonly string[];
  readonly windows: readonly DesktopWindow[];
  readonly apps: readonly Instance[];
}

type Owner = { id: string; entry: string; native: boolean; windows: DesktopWindow[]; contents: Content[] };
type Surface = { owner: Owner; role: "window/v1" | "single-window/v1" | "content/v1" | "native-window/v1" };

function owners(items: unknown[], entries: Set<string>, ids: Set<string>, native: ReadonlySet<string>) {
  const apps = new Map<string, Owner>();
  for (const app of items) {
    if (!fields(app, ["entry", "id"]) || typeof app.entry !== "string" || !entries.delete(app.entry)
      || !identity(app.id) || ids.has(app.id)) return null;
    ids.add(app.id);
    apps.set(app.id, { id: app.id, entry: app.entry, native: native.has(app.entry), windows: [], contents: [] });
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
    if (!owner || owner.entry !== item.publication || owner.native !== (role === "native-window/v1")
      || (role !== "window/v1" && role !== "single-window/v1" && role !== "content/v1" && role !== "native-window/v1")) return null;
    ids.add(item.id);
    surfaces.set(item.id, { owner, role });
  }
  return surfaces;
}

function readLoans(rows: unknown[], items: Map<string, Surface>, lenders: Set<string>,
  hosts: Set<string>, ids: Set<string>) {
  const loans = new Map<string, Loan>();
  for (const row of rows) {
    if (!fields(row, ["surface", "binding", "destination", "origin"])) return null;
    const { surface, binding, destination, origin } = row;
    if (!identity(surface) || loans.has(surface) || !identity(binding) || ids.has(binding)) return null;
    const item = items.get(surface);
    if (item?.role !== "content/v1" || !lenders.has(item.owner.entry)) return null;
    if (!fields(destination, ["parent", "slot"]) || destination.slot !== "guest"
      || !identity(destination.parent)) return null;
    const host = items.get(destination.parent);
    if (!host || host.owner === item.owner || (host.role !== "window/v1" && host.role !== "native-window/v1")
      || !hosts.has(host.owner.entry)) return null;
    let home: Location | null = null;
    if (origin !== null) {
      if (!fields(origin, ["parent", "slot"]) || origin.slot !== "tabs" || !identity(origin.parent)) return null;
      const parent = items.get(origin.parent);
      if (parent?.role !== "window/v1" || parent.owner !== item.owner) return null;
      home = { parent: origin.parent, slot: "tabs" };
    }
    ids.add(binding);
    loans.set(surface, { surface, binding, origin: home, destination: { parent: destination.parent, slot: "guest" } });
  }
  return loans;
}

function attachments(slots: unknown[], root: string, surfaces: Map<string, Surface>, loans: Map<string, Loan>) {
  const children = new Map<string, string[]>();
  const locations = new Map<string, Location | null>();
  const guests = new Map<string, Loan>();
  for (const row of slots) {
    if (!fields(row, ["parent", "slot", "children"]) || !identity(row.parent) || !Array.isArray(row.children)) return null;
    if (row.slot === "guest") {
      const loan = loans.get(row.children[0]);
      if (row.children.length !== 1 || guests.has(row.parent) || loan?.destination.parent !== row.parent) return null;
      guests.set(row.parent, loan);
      continue;
    }
    if (children.has(row.parent)) return null;
    const parent = surfaces.get(row.parent);
    const top = row.parent === root;
    if (!top && (!parent || parent.role === "content/v1" || parent.role === "native-window/v1")) return null;
    const slot = parent?.role === "single-window/v1" ? "content" : "tabs";
    if (row.slot !== (top ? "main" : slot)) return null;
    for (const id of row.children) {
      const child = surfaces.get(id);
      if (!child || locations.has(id) || loans.has(id) || top === (child.role === "content/v1")) return null;
      if (!top && child.owner !== parent?.owner) return null;
      locations.set(id, top ? null : { parent: row.parent, slot });
    }
    children.set(row.parent, row.children);
  }
  return guests.size === loans.size ? { children, locations, guests } : null;
}

/** 先验证整个快照，再派生窗口、标签与未挂载内容。几何和焦点不随结构快照传输。 */
export function decodeTopology(data: string): DesktopSnapshot | null {
  const decoded = envelope(data);
  if (!decoded) return null;
  const { input, entries } = decoded;
  const { loans, native, launchFailed } = input;
  if (!Array.isArray(loans) || !Array.isArray(input.lenders)
    || !Array.isArray(native) || !native.every(identity) || new Set(native).size !== native.length) return null;
  const programs: { key: string; title: string }[] = [];
  const launchers = input.programs === undefined ? [] : input.programs;
  if (!Array.isArray(launchers)) return null;
  for (const item of launchers) {
    if (!fields(item, ["publication", "title"]) || !identity(item.publication)
      || !native.includes(item.publication) || entries.has(item.publication)
      || typeof item.title !== "string" || !item.title) return null;
    entries.add(item.publication);
    programs.push({ key: item.publication, title: item.title });
  }
  const registry = readApplications(input, decoded.base.nodes, new Set(native));
  if (!registry) return null;
  const { applications, nodes, inline, legacy } = registry;
  if (inline) entries.add(bundled);
  const lenders = new Set<string>();
  for (const key of input.lenders) {
    if (!identity(key) || !applications.get(key)?.tabs || lenders.has(key)) return null;
    lenders.add(key);
  }
  const hostRows = input.hosts === undefined ? [] : input.hosts;
  if (!Array.isArray(hostRows)) return null;
  const hosts = new Set<string>();
  for (const key of hostRows) {
    if (typeof key !== "string" || hosts.has(key) || !entries.has(key)
      || (!native.includes(key) && !applications.get(key)?.tabs)) return null;
    hosts.add(key);
  }
  if (legacy && inline) hosts.add(bundled);
  const tree = readStructure(input, entries, new Set(native), loans, lenders, hosts);
  if (!tree) return null;
  for (const win of tree.windows) {
    if (!win.native && !win.single && !applications.get(win.entry)?.tabs) return null;
  }
  const apps = readSessions(input.sessions, tree.apps);
  if (!apps) return null;
  if (launchFailed !== undefined && (!identity(launchFailed) || !native.includes(launchFailed)
    || apps.some(a => a.entry === launchFailed))) return null;
  return { ...decoded.base, ...tree, apps, programs, launchFailed, applications, nodes,
    lenders: [...lenders], hosts: [...hosts] };
}

/** 只读结构投影。入口类别由宿主提供，不能从首窗猜测零窗实例的类型。 */
export function readStructure(
  input: Record<string, unknown>, entries: ReadonlySet<string>, native: ReadonlySet<string>,
  rows: unknown[] = [], lenders: Set<string> = new Set(), hosts: Set<string> = new Set(),
): Pick<DesktopSnapshot, "desktop" | "windows" | "apps"> | null {
  const { desktop, surfaces, slots } = input;
  if (!identity(desktop) || !Array.isArray(input.apps) || !Array.isArray(surfaces) || !Array.isArray(slots)) return null;
  for (const key of native) if (!identity(key) || !entries.has(key) || lenders.has(key)) return null;
  const ids = new Set([desktop]);
  const apps = owners(input.apps, new Set(entries), ids, native);
  if (!apps) return null;
  const items = surfacesOf(surfaces, apps, ids);
  if (!items) return null;
  const loans = readLoans(rows, items, lenders, hosts, ids);
  if (!loans) return null;
  const tree = attachments(slots, desktop, items, loans);
  if (!tree) return null;
  const contents = new Map<string, Content>();
  for (const [id, { owner, role }] of items) {
    if (role !== "content/v1") {
      if (!tree.locations.has(id)) return null;
      continue;
    }
    const content = { id, loan: loans.get(id), number: owner.contents.length + 1, source: tree.locations.get(id) ?? null };
    contents.set(id, content);
    owner.contents.push(content);
  }
  const windows: DesktopWindow[] = [];
  for (const id of tree.children.get(desktop) ?? []) {
    const { role, owner } = items.get(id)!;
    const tabs = (tree.children.get(id) ?? []).map(key => contents.get(key)!);
    const single = role === "single-window/v1";
    if (single && tabs.length !== 1) return null;
    const win = { id, guest: tree.guests.get(id), entry: owner.entry, native: owner.native, single, tabs };
    windows.push(win);
    owner.windows.push(win);
  }
  return { desktop, windows, apps: Array.from(apps.values()) };
}
