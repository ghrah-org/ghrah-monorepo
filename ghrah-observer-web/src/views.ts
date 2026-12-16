import { h, onUnmounted, shallowRef, type VNode } from "vue";
import { nodeKey, type DirectoryNode } from "./directory.ts";
import type { ObserverHost } from "./host-contract.ts";
import { moduleCache } from "./modules.ts";

type PublishedNode = DirectoryNode & { readonly publication?: string };
type Placeholder = (node: DirectoryNode, retry?: () => void) => VNode;

function childrenByParent(nodes: readonly PublishedNode[]) {
  const groups = new Map<string, PublishedNode[]>();
  for (const node of nodes) {
    if (!node.parent) continue;
    const key = nodeKey(node.parent);
    const group = groups.get(key) ?? [];
    group.push(node);
    groups.set(key, group);
  }
  return groups;
}

/** 有效发布决定视图身份，同一制品重新发布时只复用代码。 */
export function useViews(defaultHost: ObserverHost, placeholder?: Placeholder) {
  const modules = moduleCache();
  const children = shallowRef(childrenByParent([]));
  onUnmounted(() => modules.retain([]));

  function update(nodes: readonly PublishedNode[]) {
    children.value = childrenByParent(nodes);
    modules.retain(nodes.map(node => node.module));
  }

  function render(node: PublishedNode, scope?: unknown, host = defaultHost): VNode | null {
    const state = modules.get(node.module);
    if (!state) return null;
    if (state.status !== "loaded") {
      const retry = state.status === "error" ? () => modules.retry(node.module) : undefined;
      return placeholder?.(node, retry) ?? null;
    }
    const entries = children.value.get(nodeKey(node)) ?? [];
    const slots = Object.fromEntries(entries.map((child) => [
      child.slot, (props: unknown) => render(child, props, host),
    ]));
    const key = node.publication ?? JSON.stringify([nodeKey(node), node.module]);
    return h(state.component, { key, host, ...(scope === undefined ? {} : { scope }) }, slots);
  }
  return { update, render };
}
