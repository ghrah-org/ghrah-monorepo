import assert from "node:assert/strict";
import test from "node:test";
import { layoutActionChain, NODE_WIDTH } from "../../src/agent-action-chain-layout.ts";
import type { ChainNode } from "../../src/agent-manager-client.ts";

function node(node_id: string, parent_node_id: string | null, sequence: string): ChainNode {
  return {
    node_id, parent_node_id, sequence, session_id: "session", branch_id: "main", kind: "tool_requested",
    recorded_at: "2026-12-06T00:00:00Z", turn_id: null, instance_id: null, call_id: null, tool_name: null,
    error_code: null,
  };
}

test("向左补页时将断开的父边接回实际节点，最新节点仍位于右侧", () => {
  const root = node("root", null, "9007199254740993");
  const first = node("first", root.node_id, "9007199254740994");
  const head = node("head", first.node_id, "9007199254740995");
  const recent = layoutActionChain([head, first]);
  assert.deepEqual(recent.nodes.map(({ node }) => node.node_id), ["first", "head"]);
  assert.deepEqual(recent.edges.map(({ toId, dashed }) => [toId, dashed]), [["first", true], ["head", false]]);

  const loaded = layoutActionChain([head, first, root]);
  assert.deepEqual(loaded.nodes.map(({ node }) => node.node_id), ["root", "first", "head"]);
  assert.deepEqual(loaded.edges.map(({ toId, dashed }) => [toId, dashed]), [["first", false], ["head", false]]);
  assert.ok(loaded.nodes[2]!.x > loaded.nodes[1]!.x + NODE_WIDTH);
  assert.equal(loaded.nodes[2]!.x - recent.nodes[1]!.x, loaded.nodes[1]!.x - recent.nodes[0]!.x);
});

test("共享父节点的同层子节点分行显示，跨行边使用虚线", () => {
  const graph = layoutActionChain([node("right", "root", "3"), node("left", "root", "2"), node("root", null, "1")]);
  const [root, left, right] = graph.nodes;
  assert.equal(left!.x, right!.x);
  assert.equal(root!.y, left!.y);
  assert.ok(right!.y > left!.y);
  assert.deepEqual(graph.edges.map(({ dashed }) => dashed), [false, true]);
});
