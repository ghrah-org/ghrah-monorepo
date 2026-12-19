import { defineComponent, h, onErrorCaptured, onBeforeUnmount, shallowRef, type VNode, type PropType } from "vue";
import { nodeKey, type DirectoryNode } from "./directory.ts";
import type { ObserverHost } from "./host-contract.ts";
import { viewHost } from "./view-host.ts";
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

/** 用父链和本次发布标识挂载点，不把全局修订或窗口位置放入键。 */
function mountKeys(nodes: readonly PublishedNode[], epoch?: string) {
  const lookup = new Map(nodes.map(node => [nodeKey(node), node]));
  const keys = new Map<PublishedNode, string>();
  for (const node of nodes) {
    const chain = [];
    let current: PublishedNode | undefined = node;
    while (current) {
      chain.push(current.publication ?? [current.id, current.owner, current.module, current.slot]);
      current = current.parent && lookup.get(nodeKey(current.parent));
    }
    keys.set(node, JSON.stringify([epoch, chain]));
  }
  return keys;
}

export function useViews(defaultHost: ObserverHost, labels: ViewLabels) {
  const modules = moduleCache();
  const children = shallowRef(childrenByParent([]));
  let keys = mountKeys([]);
  const mounted = new Set<{ key: string; content?: string; dispose: () => void }>();

  // 每次局部重试都取得新的作用域，选项卡移动时沿用原作用域。
  const Instance = defineComponent({
    props: {
      base: { type: Object as PropType<ObserverHost>, required: true },
      mount: { type: String, required: true },
    },
    setup(props, { slots }) {
      const { host, dispose } = viewHost(props.base);
      const entry = { key: props.mount, content: host.contentId, dispose };
      mounted.add(entry);
      onBeforeUnmount(() => { mounted.delete(entry); dispose(); });
      return () => slots.default?.(host)[0];
    },
  });

  function update(nodes: readonly PublishedNode[], epoch?: string, contents?: ReadonlySet<string>) {
    const next = mountKeys(nodes, epoch);
    const live = new Set(next.values());
    const renewed = new Set<string>();
    for (const [node, key] of keys) if (!live.has(key)) renewed.add(node.module);
    for (const [node, key] of keys) if (live.has(key)) renewed.delete(node.module);
    keys = next;
    children.value = childrenByParent(nodes);
    modules.retain(nodes.map(node => node.module), renewed);
    for (const entry of mounted) {
      if (!live.has(entry.key) || (entry.content && !contents?.has(entry.content))) {
        mounted.delete(entry);
        entry.dispose();
      }
    }
  }
  onBeforeUnmount(() => update([]));

  function render(node: PublishedNode, scope?: unknown, host = defaultHost): VNode | null {
    const state = modules.get(node.module);
    const key = keys.get(node);
    if (!state || !key) return null;
    if (state.status !== "loaded") {
      if (state.status === "loading") return h("div", { key, class: "obs-loading", role: "status" }, labels.loading);
      return failure(labels.loadFailed(node.id), labels.retry, () => {
        if (keys.has(node) && modules.get(node.module) === state) modules.retry(node.module);
      }, key);
    }
    const entries = children.value.get(nodeKey(node)) ?? [];
    const slots = Object.fromEntries(entries.map((child) => [
      child.slot, (props: unknown) => render(child, props, host),
    ]));
    return h(ViewBoundary, { key, message: labels.viewFailed(node.id), retry: labels.retry }, {
      default: () => h(Instance, { base: host, mount: key }, {
        default: (scoped: ObserverHost) =>
          h(state.component, { host: scoped, ...(scope === undefined ? {} : { scope }) }, slots),
      }),
    });
  }
  return { update, render };
}
