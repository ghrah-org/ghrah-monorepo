import type { Component, VNode } from "vue";
import { createApp, h, markRaw, onUnmounted, ref, shallowRef } from "vue";
import type { DirectoryNode } from "./directory.ts";
import { decodeDirectory, nodeKey } from "./directory.ts";
import { host } from "./host.ts";

type ActiveNode = DirectoryNode & { readonly key: string };
type ModuleState =
  | { readonly status: "loading" | "error" }
  | { readonly status: "loaded"; readonly component: Component };
type RenderedNode = ActiveNode & { readonly state: ModuleState };

function isComponent(value: unknown): value is Component {
  return typeof value === "function"
    || (typeof value === "object" && value !== null && !Array.isArray(value));
}

function renderRoots(nodes: readonly RenderedNode[]): (VNode | null)[] {
  const children = new Map<string, RenderedNode[]>();
  for (const node of nodes) {
    if (!node.parent) continue;
    const key = nodeKey(node.parent);
    const group = children.get(key) ?? [];
    group.push(node);
    children.set(key, group);
  }

  function renderNode(node: RenderedNode, scope?: unknown): VNode | null {
    if (node.state.status !== "loaded") return null;
    const entries = children.get(node.key) ?? [];
    const slots = Object.fromEntries(entries.map((child) => [
      child.slot,
      (props: unknown) => renderNode(child, props),
    ]));
    const props = { key: node.key, host, ...(scope === undefined ? {} : { scope }) };
    return h(node.state.component, props, slots);
  }

  return nodes.filter((node) => !node.parent && node.slot === "main").map((node) => renderNode(node));
}

createApp({
  setup() {
    const status = ref("正在连接");
    const rendered = shallowRef<RenderedNode[]>([]);
    const modules = new Map<string, ModuleState>();
    let active: ActiveNode[] = [];
    const source = new EventSource("/observer/events");

    function renderActive() {
      rendered.value = active.map((node) => ({
        ...node,
        state: modules.get(node.key) ?? { status: "loading" },
      }));
    }

    async function load(node: ActiveNode) {
      const loading: ModuleState = { status: "loading" };
      modules.set(node.key, loading);
      let state: ModuleState;
      try {
        const module: { default?: unknown } = await import(node.module);
        state = isComponent(module.default)
          ? { status: "loaded", component: markRaw(module.default) }
          : { status: "error" };
      } catch {
        state = { status: "error" };
      }
      if (modules.get(node.key) === loading) {
        modules.set(node.key, state);
        renderActive();
      }
    }

    source.onmessage = (event: MessageEvent<string>) => {
      const directory = decodeDirectory(event.data);
      if (directory.status !== "ready") {
        status.value = directory.status === "unsupported" ? "目录版本不兼容" : "无法读取构件目录";
        return;
      }
      status.value = "已连接";
      active = directory.nodes.map((node) => ({ ...node, key: nodeKey(node) }));
      const activeKeys = new Set(active.map((node) => node.key));
      for (const key of modules.keys()) {
        if (!activeKeys.has(key)) modules.delete(key);
      }
      for (const node of active) {
        if (!modules.has(node.key)) void load(node);
      }
      renderActive();
    };
    source.onerror = () => {
      status.value = "正在重新连接";
      active = [];
      modules.clear();
      renderActive();
    };
    onUnmounted(() => {
      source.close();
      modules.clear();
    });

    return () => [
      h("main", renderRoots(rendered.value)),
      h("footer", { class: "observer-connection", role: "status" }, status.value),
    ];
  },
}).mount("#app");
