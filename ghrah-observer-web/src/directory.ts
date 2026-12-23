interface NodeIdentity {
  readonly id: string;
  readonly owner: string;
}

export interface PublishedNode extends NodeIdentity {
  readonly slot: string;
  readonly module: string;
  readonly parent?: NodeIdentity;
  readonly component: string;
  readonly publication: string;
}

export interface Directory {
  readonly status: "ready";
  readonly schema: 1;
  readonly epoch: string;
  readonly revision: number;
  readonly nodes: readonly PublishedNode[];
}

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

function readNode(input: unknown): PublishedNode | null {
  if (!fields(input, ["id", "owner", "slot", "module", "parent", "component", "publication"])) return null;
  const ref = reference(input);
  const { slot, module, component, publication } = input;
  if (!ref || typeof slot !== "string" || !/^[a-z][a-z0-9-]*$/.test(slot)
    || typeof module !== "string" || !/^\/components\/[a-z][a-z0-9-]*\/[a-zA-Z0-9_-]+\.js$/.test(module)
    || typeof component !== "string" || component !== module.split("/")[2] || !identity(publication)) return null;
  const parent = reference(input.parent);
  if ("parent" in input ? !parent || !fields(input.parent, ["id", "owner"]) : slot !== "main") return null;
  return Object.freeze({ ...ref, slot, module, component, publication, ...(parent && { parent }) });
}

export function nodeKey(node: NodeIdentity): string {
  return JSON.stringify([node.id, node.owner]);
}

/** 普通页和桌面共享同一套发布身份、挂载位置与父链校验。 */
export function publishedNodes(input: unknown): readonly PublishedNode[] | null {
  if (!Array.isArray(input)) return null;
  const nodes = new Map<string, PublishedNode>();
  const publications = new Set<string>();
  const components = new Set<string>();
  const slots = new Set<string>();
  for (const raw of input) {
    const node = readNode(raw);
    if (!node || nodes.has(nodeKey(node)) || publications.has(node.publication)
      || components.has(node.component)) return null;
    publications.add(node.publication);
    components.add(node.component);
    nodes.set(nodeKey(node), node);
    if (node.parent) {
      const key = JSON.stringify([nodeKey(node.parent), node.slot]);
      if (slots.has(key)) return null;
      slots.add(key);
    }
  }
  const checked = new Set<PublishedNode>();
  for (const node of nodes.values()) {
    const path = new Set<PublishedNode>();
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

/** 解码完整快照，不从上次有效目录补全字段。 */
export function decodeDirectory(data: string): DirectoryResult {
  let input: unknown;
  try { input = JSON.parse(data); }
  catch { return { status: "invalid" }; }
  if (!record(input)) return { status: "invalid" };
  if (input.schema !== 1) return { status: "unsupported" };
  const { epoch, revision } = input;
  if (!fields(input, ["schema", "epoch", "revision", "nodes"])) return { status: "invalid" };
  if (!identity(epoch) || !counter(revision)) return { status: "invalid" };
  const nodes = publishedNodes(input.nodes);
  return nodes ? Object.freeze({ status: "ready", schema: 1, epoch, revision, nodes }) : { status: "invalid" };
}
