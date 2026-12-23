interface NodeIdentity {
  readonly id: string;
  readonly owner: string;
}

export interface DirectoryNode extends NodeIdentity {
  readonly slot: string;
  readonly module: string;
  readonly parent?: NodeIdentity;
}

export interface DirectoryContribution {
  readonly point: string;
  readonly id: string;
  readonly label: string;
  readonly order: number;
  readonly icon: string;
  readonly view: string;
  readonly owner: string;
  readonly module: string;
}

export type DirectoryResult =
  | {
    readonly status: "ready";
    readonly nodes: readonly DirectoryNode[];
    readonly contributions: readonly DirectoryContribution[];
  }
  | { readonly status: "invalid" | "unsupported" };

const MODULE_PATH = /^\/components\/[a-z][a-z0-9-]*\/[a-zA-Z0-9_-]+\.js$/;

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
    && MODULE_PATH.test(input.module)
    && (!("parent" in input) || isIdentity(input.parent));
}

function isContribution(input: unknown): input is DirectoryContribution {
  if (!isRecord(input)) return false;
  const { point, id, label, order, icon, view, owner, module } = input;
  return typeof point === "string" && /^[a-z][a-z0-9-]*(?:\.[a-z][a-z0-9-]*)+$/.test(point)
    && point.length <= 80
    && typeof id === "string" && /^[a-z][a-z0-9-]{0,63}$/.test(id)
    && typeof label === "string" && label.trim().length > 0 && label.length <= 64
    && typeof order === "number" && Number.isInteger(order) && order >= -10000 && order <= 10000
    && typeof icon === "string" && /^[A-Za-z_$][A-Za-z0-9_$]{0,127}$/.test(icon)
    && typeof view === "string" && /^[A-Za-z_$][A-Za-z0-9_$]{0,127}$/.test(view)
    && typeof owner === "string" && owner.length > 0
    && typeof module === "string" && MODULE_PATH.test(module);
}

function isContributionList(input: unknown[]): input is DirectoryContribution[] {
  const keys = new Set<string>();
  for (const item of input) {
    if (!isContribution(item)) return false;
    const key = JSON.stringify([item.point, item.id]);
    if (keys.has(key)) return false;
    keys.add(key);
  }
  return true;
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
  if (!isRecord(input)) return { status: "invalid" };
  if (input.schema !== 1) return { status: "unsupported" };
  if (!Array.isArray(input.nodes) || !input.nodes.every(isNode) || !hasValidParentChains(input.nodes)) {
    return { status: "invalid" };
  }
  const contributions = "contributions" in input ? input.contributions : [];
  if (!Array.isArray(contributions) || !isContributionList(contributions)) {
    return { status: "invalid" };
  }
  return { status: "ready", nodes: input.nodes, contributions };
}
