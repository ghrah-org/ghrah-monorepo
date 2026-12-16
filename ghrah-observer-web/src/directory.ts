interface NodeIdentity {
  readonly id: string;
  readonly owner: string;
}

export interface DirectoryNode extends NodeIdentity {
  readonly slot: string;
  readonly module: string;
  readonly parent?: NodeIdentity;
}

export type DirectoryResult =
  | { readonly status: "ready"; readonly nodes: readonly DirectoryNode[] }
  | { readonly status: "invalid" | "unsupported" };

function isRecord(input: unknown): input is Record<string, unknown> {
  return typeof input === "object" && input !== null && !Array.isArray(input);
}

function isIdentity(input: unknown): input is NodeIdentity & Record<string, unknown> {
  return isRecord(input)
    && typeof input.id === "string" && input.id.length > 0
    && typeof input.owner === "string" && input.owner.length > 0;
}

function isNode(input: unknown): input is DirectoryNode {
  return isIdentity(input)
    && typeof input.slot === "string"
    && typeof input.module === "string"
    && /^\/components\/[a-z][a-z0-9-]*\/[a-zA-Z0-9_-]+\.js$/.test(input.module)
    && (!("parent" in input) || isIdentity(input.parent));
}

export function nodeKey(node: NodeIdentity): string {
  return JSON.stringify([node.id, node.owner]);
}

function hasValidParentChains(nodes: readonly DirectoryNode[]): boolean {
  const byKey = new Map(nodes.map((node) => [nodeKey(node), node]));
  if (byKey.size !== nodes.length) return false;
  for (const node of nodes) {
    const visited = new Set([nodeKey(node)]);
    let parent = node.parent;
    while (parent) {
      const key = nodeKey(parent);
      const entry = byKey.get(key);
      if (!entry || visited.has(key)) return false;
      visited.add(key);
      parent = entry.parent;
    }
  }
  return true;
}

/** 校验目录协议和模块地址，再交给浏览器模块加载器。 */
export function decodeDirectory(data: string): DirectoryResult {
  let input: unknown;
  try {
    input = JSON.parse(data);
  } catch {
    return { status: "invalid" };
  }
  return validateDirectory(input);
}

export function validateDirectory(input: unknown): DirectoryResult {
  if (!isRecord(input)) return { status: "invalid" };
  if (input.schema !== 1) return { status: "unsupported" };
  if (!Array.isArray(input.nodes) || !input.nodes.every(isNode) || !hasValidParentChains(input.nodes)) {
    return { status: "invalid" };
  }
  return { status: "ready", nodes: input.nodes };
}
