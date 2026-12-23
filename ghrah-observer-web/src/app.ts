import type { Component, VNode } from "vue";
import { createApp, h, markRaw, onUnmounted, shallowRef } from "vue";
import type { DirectoryContribution, DirectoryNode } from "./directory.ts";
import { decodeDirectory, nodeKey } from "./directory.ts";
import { createHost } from "./host.ts";
import type {
  ObserverConnectionState, ObserverHost, ObserverUi, ObserverUiContribution,
} from "./host-contract.ts";

type ActiveNode = DirectoryNode & { readonly key: string; readonly moduleKey: string };
type ModuleState =
  | { readonly status: "loading" | "error" }
  | { readonly status: "loaded"; readonly component: Component };
type RenderedNode = ActiveNode & { readonly state: ModuleState };
type ContributionModuleState =
  | { readonly status: "loading" | "error" }
  | { readonly status: "loaded"; readonly exports: Record<string, unknown> };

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
    const contributionModules = new Map<string, ContributionModuleState>();
    const uiListeners = new Set<(value: readonly ObserverUiContribution[]) => void>();
    let active: ActiveNode[] = [];
    let activeContributions: DirectoryContribution[] = [];
    let resolvedContributions: readonly ObserverUiContribution[] = Object.freeze([]);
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
    const ui: ObserverUi = Object.freeze({
      get contributions() { return resolvedContributions; },
      subscribe(listener: (value: readonly ObserverUiContribution[]) => void) {
        uiListeners.add(listener);
        listener(resolvedContributions);
        return () => { uiListeners.delete(listener); };
      },
    });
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
    }, ui);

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

    function publishContributions() {
      resolvedContributions = Object.freeze(activeContributions.flatMap((entry) => {
        const state = contributionModules.get(entry.module);
        if (state?.status !== "loaded") return [];
        const icon = state.exports[entry.icon];
        const view = state.exports[entry.view];
        if (!isComponent(icon) || !isComponent(view)) return [];
        return [Object.freeze<ObserverUiContribution>({
          point: entry.point,
          id: entry.id,
          label: entry.label,
          order: entry.order,
          owner: entry.owner,
          module: entry.module,
          icon: markRaw(icon),
          view: markRaw(view),
        })];
      }));
      for (const listener of [...uiListeners]) {
        try {
          listener(resolvedContributions);
        } catch {
          // 单个扩展的订阅异常不能阻止其他宿主接收更新。
        }
      }
    }

    async function loadContribution(moduleUrl: string) {
      const loading: ContributionModuleState = { status: "loading" };
      contributionModules.set(moduleUrl, loading);
      let state: ContributionModuleState;
      try {
        const module: Record<string, unknown> = await import(moduleUrl);
        state = { status: "loaded", exports: module };
      } catch {
        state = { status: "error" };
      }
      if (contributionModules.get(moduleUrl) === loading) {
        contributionModules.set(moduleUrl, state);
        publishContributions();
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
      activeContributions = [...directory.contributions];
      const contributionUrls = new Set(activeContributions.map((item) => item.module));
      for (const url of contributionModules.keys()) {
        if (!contributionUrls.has(url)) contributionModules.delete(url);
      }
      for (const url of contributionUrls) {
        if (!contributionModules.has(url)) void loadContribution(url);
      }
      renderActive();
      publishContributions();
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
      uiListeners.clear();
      contributionModules.clear();
    });

    return () => h("main", renderRoots(rendered.value, host));
  },
}).mount("#app");
