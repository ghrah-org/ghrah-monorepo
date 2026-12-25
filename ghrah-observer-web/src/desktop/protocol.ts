import { counter, fields, nodeKey, publishedNodes, type PublishedNode } from "../directory.ts";
export { fields, identity, type PublishedNode } from "../directory.ts";


export const editor = "@editor";
export const preferences = "@preferences";
export type Action = "launch" | "show" | "close" | "exit";
const errors = ["STALE_REVISION", "STALE_TARGET", "ALREADY_VISIBLE", "INVALID_COMMAND"] as const;
export type Rejection = typeof errors[number];

export interface Snapshot {
  readonly catalog: number;
  readonly revision: number;
  readonly nodes: readonly PublishedNode[];
  readonly receipt?: { readonly request: number; readonly error: Rejection | null };
}

function readNodes(input: unknown) {
  if (!fields(input, ["schema", "nodes"]) || input.schema !== 1) return null;
  return publishedNodes(input.nodes);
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
    "surfaces", "slots", "editor", "lenders", "loans", "native", "sessions", "programs", "launchFailed", "hosts"];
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
