import { defineComponent, h, onErrorCaptured, onUnmounted, shallowRef, type VNode } from "vue";
import { nodeKey, type DirectoryNode } from "./directory.ts";
import type { ObserverHost } from "./host-contract.ts";
import { moduleCache } from "./modules.ts";

type PublishedNode = DirectoryNode & { readonly publication?: string };

interface ViewLabels {
  loading: string;
  retry: string;
  loadFailed(id: string): string;
  viewFailed(id: string): string;
}

function failure(message: string, label: string, retry: () => void, key?: string) {
  return h("div", { key, class: "obs-error", role: "alert" }, [
    message, h("button", { type: "button", onClick: retry }, label),
  ]);
}

/** 每个挂载点独立处理构件异常，重建视图时仍复用已加载的模块。 */
const ViewBoundary = defineComponent({
  props: { message: { type: String, required: true }, retry: { type: String, required: true } },
  setup(props, { slots }) {
    const failed = shallowRef(false);
    onErrorCaptured((_error, _instance, info) => {
      failed.value = true;
      console.error("构件运行失败", info);
      return false;
    });
    return () => failed.value
      ? failure(props.message, props.retry, () => { failed.value = false; })
      : slots.default?.()[0];
  },
});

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
export function useViews(defaultHost: ObserverHost, labels: ViewLabels) {
  const modules = moduleCache();
  const children = shallowRef(childrenByParent([]));
  const active = new Set<PublishedNode>();
  onUnmounted(() => { active.clear(); modules.retain([]); });

  function update(nodes: readonly PublishedNode[]) {
    active.clear();
    for (const node of nodes) active.add(node);
    children.value = childrenByParent(nodes);
    modules.retain(nodes.map(node => node.module));
  }

  function render(node: PublishedNode, scope?: unknown, host = defaultHost): VNode | null {
    const state = modules.get(node.module);
    if (!state) return null;
    const key = node.publication ?? JSON.stringify([nodeKey(node), node.module]);
    if (state.status !== "loaded") {
      if (state.status === "loading") return h("div", { key, role: "status" }, labels.loading);
      return failure(labels.loadFailed(node.id), labels.retry, () => {
        if (active.has(node) && modules.get(node.module) === state) modules.retry(node.module);
      }, key);
    }
    const entries = children.value.get(nodeKey(node)) ?? [];
    const slots = Object.fromEntries(entries.map((child) => [
      child.slot, (props: unknown) => render(child, props, host),
    ]));
    return h(ViewBoundary, { key, message: labels.viewFailed(node.id), retry: labels.retry }, {
      default: () => h(state.component, { host, ...(scope === undefined ? {} : { scope }) }, slots),
    });
  }
  return { update, render };
}
