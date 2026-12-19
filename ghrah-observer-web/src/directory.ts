interface NodeIdentity {
  readonly id: string;
  readonly owner: string;
}

export interface DirectoryNode extends NodeIdentity {
  readonly slot: string;
  readonly module: string;
  readonly parent?: NodeIdentity;
}

export interface PublishedNode extends DirectoryNode {
  readonly component: string;
  readonly publication: string;
}

export type Directory =
  | { readonly status: "ready"; readonly schema: 1; readonly nodes: readonly DirectoryNode[] }
  | { readonly status: "ready"; readonly schema: 2; readonly epoch: string; readonly revision: number;
      readonly nodes: readonly PublishedNode[] };

type DirectoryResult = Directory | { readonly status: "invalid" | "unsupported" };

function record(input: unknown): input is Record<string, unknown> {
  return typeof input === "object" && input !== null && !Array.isArray(input);
}

export function fields(input: unknown, names: readonly string[]): input is Record<string, unknown> {
  return record(input) && Object.keys(input).every(key => names.includes(key));
}

export function identity(value: unknown): value is string {
  return typeof value === "string" && /^[a-f0-9]{32}$/.test(value);
}

export function counter(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
}

function reference(value: unknown): NodeIdentity | null {
  if (!record(value) || typeof value.id !== "string" || !/^[a-zA-Z0-9_.-]+$/.test(value.id)
    || typeof value.owner !== "string" || !value.owner.trim()) return null;
  return Object.freeze({ id: value.id, owner: value.owner });
}

/** 只投影旧协议的字段，不能将扩展字段当成可信发布身份。 */
function base(input: unknown): DirectoryNode | null {
  const ref = reference(input);
  if (!ref || !record(input) || typeof input.slot !== "string" || !/^[a-z][a-z0-9-]*$/.test(input.slot)
    || typeof input.module !== "string" || !/^\/components\/[a-z][a-z0-9-]*\/[a-zA-Z0-9_-]+\.js$/.test(input.module)) return null;
  const parent = reference(input.parent);
  if ("parent" in input ? !parent : input.slot !== "main") return null;
  return Object.freeze({ ...ref, slot: input.slot, module: input.module, ...(parent && { parent }) });
}

export function nodeKey(node: NodeIdentity): string {
  return JSON.stringify([node.id, node.owner]);
}

function tree<T extends DirectoryNode>(input: unknown, decode: (raw: unknown) => T | null): readonly T[] | null {
  if (!Array.isArray(input)) return null;
  const nodes = new Map<string, T>();
  const slots = new Set<string>();
  for (const raw of input) {
    const node = decode(raw);
    if (!node || nodes.has(nodeKey(node))) return null;
    nodes.set(nodeKey(node), node);
    if (node.parent) {
      const key = JSON.stringify([nodeKey(node.parent), node.slot]);
      if (slots.has(key)) return null;
      slots.add(key);
    }
  }
  const checked = new Set<T>();
  for (const node of nodes.values()) {
    const path = new Set<T>();
    let current = node;
    while (!checked.has(current) && current.parent) {
      const parent = nodes.get(nodeKey(current.parent));
      if (!parent || path.has(current)) return null;
      path.add(current);
      current = parent;
    }
    for (const entry of path) checked.add(entry);
  }
  return Object.freeze([...nodes.values()]);
}

/** 仅桌面目录和明确选定的普通页新版目录允许发布字段。 */
export function publishedNodes(input: unknown): readonly PublishedNode[] | null {
  const publications = new Set<string>();
  const components = new Set<string>();
  return tree(input, raw => {
    const node = base(raw);
    if (!node || !fields(raw, ["id", "owner", "slot", "module", "parent", "component", "publication"])
      || (node.parent && !fields(raw.parent, ["id", "owner"]))) return null;
    const { component, publication } = raw;
    if (typeof component !== "string" || component !== node.module.split("/")[2]
      || !identity(publication) || publications.has(publication) || components.has(component)) return null;
    publications.add(publication);
    components.add(component);
    return Object.freeze({ ...node, component, publication });
  });
}

/** 解码完整快照，不从上次有效目录补全字段。 */
export function decodeDirectory(data: string): DirectoryResult {
  let input: unknown;
  try { input = JSON.parse(data); }
  catch { return { status: "invalid" }; }
  if (!record(input)) return { status: "invalid" };
  if (input.schema === 1) {
    const nodes = tree(input.nodes, base);
    return nodes ? Object.freeze({ status: "ready", schema: 1, nodes }) : { status: "invalid" };
  }
  if (input.schema !== 2) return { status: "unsupported" };
  const { epoch, revision } = input;
  if (!fields(input, ["schema", "epoch", "revision", "nodes"])) return { status: "invalid" };
  if (!identity(epoch) || !counter(revision)) return { status: "invalid" };
  const nodes = publishedNodes(input.nodes);
  return nodes ? Object.freeze({ status: "ready", schema: 2, epoch, revision, nodes }) : { status: "invalid" };
}
