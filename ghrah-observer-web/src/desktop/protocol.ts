import { validateDirectory, nodeKey, type DirectoryNode } from "../directory.ts";

export const editor = "@editor";
export const preferences = "@preferences";
export type Action = "launch" | "show" | "close" | "exit";
const errors = ["STALE_REVISION", "STALE_TARGET", "ALREADY_VISIBLE", "INVALID_COMMAND"] as const;
export type Rejection = typeof errors[number];

export interface PublishedNode extends DirectoryNode {
  readonly component: string;
  readonly publication: string;
}
export interface Snapshot {
  readonly catalog: number;
  readonly revision: number;
  readonly nodes: readonly PublishedNode[];
  readonly receipt?: { readonly request: number; readonly error: Rejection | null };
}

export function fields(value: unknown, names: string[]): value is Record<string, unknown> {
  return !!value && typeof value === "object" && !Array.isArray(value)
    && Object.keys(value).every(key => names.includes(key));
}
function counter(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
}
export function identity(value: unknown): value is string {
  return typeof value === "string" && /^[a-f0-9]{32}$/.test(value);
}

function published(node: DirectoryNode): node is PublishedNode {
  if (!fields(node, ["id", "owner", "slot", "module", "parent", "component", "publication"])) return false;
  if (!identity(node.publication) || typeof node.component !== "string") return false;
  if (!/^[a-z][a-z0-9-]*$/.test(node.component) || !node.module.startsWith("/components/" + node.component + "/")) return false;
  return node.parent ? fields(node.parent, ["id", "owner"]) : node.slot === "main";
}

function readNodes(input: unknown) {
  if (!fields(input, ["schema", "nodes"])) return null;
  const directory = validateDirectory(input);
  if (directory.status !== "ready" || !directory.nodes.every(published)) return null;
  const nodes = directory.nodes;
  const slots = new Set<string>();
  for (const node of nodes) {
    if (!node.parent) continue;
    const key = JSON.stringify([nodeKey(node.parent), node.slot]);
    if (slots.has(key)) return null;
    slots.add(key);
  }
  if (new Set(nodes.map(n => n.publication)).size !== nodes.length) return null;
  if (new Set(nodes.map(n => n.component)).size !== nodes.length) return null;
  return nodes;
}

function validReceipt(value: unknown): value is NonNullable<Snapshot["receipt"]> {
  return fields(value, ["request", "error"]) && counter(value.request)
    && (value.error === null || errors.some(error => value.error === error));
}

/** 目录与回执使用同一套校验，连接预先选定版本，禁止猜测或降级。 */
export function envelope(data: string) {
  let input: unknown;
  try {
    input = JSON.parse(data);
  } catch {
    return null;
  }
  const names = ["schema", "catalog", "revision", "directory", "apps", "receipt", "desktop",
    "surfaces", "slots", "editor", "lenders", "loans", "native", "sessions", "programs", "launchFailed"];
  if (!fields(input, names) || input.schema !== 1 || !counter(input.catalog)
    || !counter(input.revision) || !Array.isArray(input.apps)) return null;
  const nodes = readNodes(input.directory);
  if (!nodes) return null;
  const entries = new Set(nodes.filter(n => !n.parent).map(n => n.publication));
  entries.add(preferences);
  const { catalog, revision, receipt } = input;
  if (receipt !== undefined && !validReceipt(receipt)) return null;
  return { input, entries, base: { catalog, revision, nodes, receipt } };
}

type Version = Pick<Snapshot, "catalog" | "revision" | "receipt"> & { readonly desktop: string };

/** 同一连接允许重复快照，目录和桌面任意一项回退都拒绝。 */
export function accepts(previous: Version | undefined, next: Version, pending?: number) {
  if (next.receipt && next.receipt.request !== pending) return false;
  return !previous || (next.desktop === previous.desktop && next.catalog >= previous.catalog && next.revision >= previous.revision);
}

export function activeNodes({ apps, nodes }: Pick<Snapshot, "nodes"> & { apps: readonly { entry: string; native: boolean }[] }) {
  const active = new Set(apps.filter(a => !a.native).map(a => a.entry));
  const byKey = new Map(nodes.map(node => [nodeKey(node), node]));
  return nodes.filter(node => {
    let root = node;
    while (root.parent) root = byKey.get(nodeKey(root.parent))!;
    return active.has(root.publication);
  });
}
