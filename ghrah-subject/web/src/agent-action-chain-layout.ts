import type { ChainNode, ChainTopology } from "./agent-manager-client.ts";

export const NODE_WIDTH = 200;
export const NODE_HEIGHT = 48;
const LAYER_GAP = 240;
const LANE_HEIGHT = 96;
const HORIZONTAL_PADDING = 24;

interface LayoutNode {
  node: ChainNode;
  layer: number;
  lane: number;
  x: number;
  y: number;
}

interface LayoutEdge {
  toId: string;
  path: string;
  dashed: boolean;
  omitted?: number;
}

/** 沿用旧画布的横向分层与父边。当前分支以 Core 倒序页拼接，故父节点始终先布局。 */
export function layoutActionChain(newestFirst: readonly ChainNode[]) {
  const placed = new Map<string, LayoutNode>();
  const lanesByLayer = new Map<number, number>();
  const edges: LayoutEdge[] = [];
  let width = 0;
  let height = 0;

  for (let index = newestFirst.length - 1; index >= 0; index -= 1) {
    const node = newestFirst[index];
    if (!node || placed.has(node.node_id)) continue;
    const parent = node.parent_node_id ? placed.get(node.parent_node_id) : undefined;
    const layer = parent ? parent.layer + 1 : 0;
    const lane = lanesByLayer.get(layer) ?? 0;
    lanesByLayer.set(layer, lane + 1);
    const x = HORIZONTAL_PADDING + layer * LAYER_GAP;
    const y = (lane + 0.5) * LANE_HEIGHT;
    placed.set(node.node_id, { node, layer, lane, x, y });
    width = Math.max(width, x + NODE_WIDTH + HORIZONTAL_PADDING);
    height = Math.max(height, (lane + 1) * LANE_HEIGHT);

    if (parent) {
      const start = parent.x + NODE_WIDTH;
      const middle = (start + x) / 2;
      edges.push({
        toId: node.node_id, path: `M ${start} ${parent.y} C ${middle} ${parent.y}, ${middle} ${y}, ${x} ${y}`,
        dashed: parent.lane !== lane,
      });
    } else if (node.parent_node_id) {
      // 尚未装入的父节点只标出边的延续方向。
      edges.push({ toId: node.node_id, path: `M 3 ${y} H ${x}`, dashed: true });
    }
  }

  return { nodes: [...placed.values()], edges, width, height };
}

/** 每个节点在最先经过它的泳道出现一次，其他泳道沿已核实的路径接入。 */
export function layoutBranchTopology(source: ChainTopology) {
  const lanes = new Map<string, number>();
  const incoming = new Map<string, Map<string, number>>();
  source.lanes.forEach((lane, index) => lane.path.forEach(({ node_id, omitted }, offset) => {
    if (!lanes.has(node_id)) lanes.set(node_id, index);
    const parent = lane.path[offset + 1];
    if (parent) {
      const edges = incoming.get(node_id) ?? new Map<string, number>();
      edges.set(parent.node_id, omitted);
      incoming.set(node_id, edges);
    }
  }));
  const placed = new Map<string, LayoutNode>();
  const edges: LayoutEdge[] = [];
  const byCreation = [...source.nodes].sort((a, b) => {
    const first = BigInt(a.sequence);
    const second = BigInt(b.sequence);
    return first < second ? -1 : first > second ? 1 : a.node_id.localeCompare(b.node_id);
  });
  let width = 0;
  for (const node of byCreation) {
    const lane = lanes.get(node.node_id);
    if (lane === undefined) continue;
    const parents = incoming.get(node.node_id);
    const previous = [...(parents?.keys() ?? [])].flatMap((key) => {
      const found = placed.get(key);
      return found ? [found] : [];
    });
    const layer = previous.length ? 1 + Math.max(...previous.map((item) => item.layer)) : 0;
    const x = HORIZONTAL_PADDING + layer * LAYER_GAP;
    const y = (lane + 0.5) * LANE_HEIGHT;
    placed.set(node.node_id, { node, layer, lane, x, y });
    width = Math.max(width, x + NODE_WIDTH + HORIZONTAL_PADDING);
    for (const parent of previous) {
      const omitted = parents?.get(parent.node.node_id) ?? 0;
      const start = parent.x + NODE_WIDTH;
      const middle = (start + x) / 2;
      edges.push({
        toId: parent.node.node_id + "-" + node.node_id,
        path: `M ${start} ${parent.y} C ${middle} ${parent.y}, ${middle} ${y}, ${x} ${y}`,
        dashed: omitted > 0 || parent.lane !== lane, omitted,
      });
    }
    if (!previous.length && node.parent_node_id) {
      edges.push({ toId: node.node_id, path: `M 3 ${y} H ${x}`, dashed: true });
    }
  }
  return { nodes: [...placed.values()], edges, width, height: source.lanes.length * LANE_HEIGHT };
}
