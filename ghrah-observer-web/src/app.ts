import type { Component, VNode } from "vue";
import { createApp, h, markRaw, onUnmounted, shallowRef } from "vue";
import type { DirectoryNode } from "./directory.ts";
import { decodeDirectory, nodeKey } from "./directory.ts";
import { createHost } from "./host.ts";
import type { ObserverConnectionState, ObserverHost } from "./host-contract.ts";

type ActiveNode = DirectoryNode & { readonly key: string; readonly moduleKey: string };
type ModuleState =
  | { readonly status: "loading" | "error" }
  | { readonly status: "loaded"; readonly component: Component };
type RenderedNode = ActiveNode & { readonly state: ModuleState };

function isComponent(value: unknown): value is Component {
  return typeof value === "function"
    || (typeof value === "object" && value !== null && !Array.isArray(value));
}

function renderRoots(nodes: readonly RenderedNode[], host: ObserverHost): (VNode | null)[] {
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
    const props = { key: node.moduleKey, host, ...(scope === undefined ? {} : { scope }) };
    return h(node.state.component, props, slots);
  }

  return nodes.filter((node) => !node.parent && node.slot === "main").map((node) => renderNode(node));
}

createApp({
  setup() {
    const rendered = shallowRef<RenderedNode[]>([]);
    const modules = new Map<string, ModuleState>();
    let active: ActiveNode[] = [];
    let source: EventSource | undefined;
    let status: ObserverConnectionState = "connecting";
    const listeners = new Set<(value: ObserverConnectionState) => void>();
    const url = new URL("/observer/events", location.href).href;
    function report(value: ObserverConnectionState) {
      if (status !== value) {
        status = value;
        for (const listener of listeners) listener(value);
      }
    }
    const host = createHost({
      url,
      subscribe(listener) {
        listeners.add(listener);
        listener(status);
        return () => { listeners.delete(listener); };
      },
      connect,
      disconnect() {
        source?.close();
        source = undefined;
        report("disconnected");
      },
    });

    function renderActive() {
      rendered.value = active.map((node) => ({
        ...node,
        state: modules.get(node.moduleKey) ?? { status: "loading" },
      }));
    }

    async function load(node: ActiveNode) {
      const loading: ModuleState = { status: "loading" };
      modules.set(node.moduleKey, loading);
      let state: ModuleState;
      try {
        const module: { default?: unknown } = await import(node.module);
        state = isComponent(module.default)
          ? { status: "loaded", component: markRaw(module.default) }
          : { status: "error" };
      } catch {
        state = { status: "error" };
      }
      if (modules.get(node.moduleKey) === loading) {
        modules.set(node.moduleKey, state);
        renderActive();
      }
    }

    function onMessage(event: MessageEvent<string>) {
      const directory = decodeDirectory(event.data);
      if (directory.status !== "ready") {
        report("invalid");
        return;
      }
      report("connected");
      active = directory.nodes.map((node) => {
        const key = nodeKey(node);
        return { ...node, key, moduleKey: JSON.stringify([key, node.module]) };
      });
      const activeKeys = new Set(active.map((node) => node.moduleKey));
      for (const key of modules.keys()) {
        if (!activeKeys.has(key)) modules.delete(key);
      }
      for (const node of active) {
        if (!modules.has(node.moduleKey)) void load(node);
      }
      renderActive();
    }
    function connect() {
      if (source) return;
      report("connecting");
      const next = new EventSource(url);
      source = next;
      next.onmessage = (event) => { if (source === next) onMessage(event); };
      next.onerror = () => { if (source === next) report("reconnecting"); };
    }
    connect();
    onUnmounted(() => {
      source?.close();
      listeners.clear();
      modules.clear();
    });

    return () => h("main", renderRoots(rendered.value, host));
  },
}).mount("#app");
