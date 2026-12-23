import { markRaw, shallowReactive, type Component } from "vue";

type ModuleState =
  | { readonly status: "loading" | "error" }
  | { readonly status: "loaded"; readonly component: Component };

function isComponent(value: unknown): value is Component {
  return typeof value === "function"
    || (typeof value === "object" && value !== null && !Array.isArray(value));
}

/** 仅复用已校验的制品地址对应的代码。视图身份由宿主另行维护。 */
export function moduleCache(load = (url: string): Promise<{ default?: unknown }> => import(url)) {
  const modules = shallowReactive(new Map<string, ModuleState>());
  let attempt = 0;

  async function start(url: string, retry = false) {
    const loading: ModuleState = { status: "loading" };
    modules.set(url, loading);
    let state: ModuleState;
    try {
      const module = await load(retry ? url + "?retry=" + ++attempt : url);
      state = isComponent(module.default)
        ? { status: "loaded", component: markRaw(module.default) }
        : { status: "error" };
    } catch {
      state = { status: "error" };
    }
    if (modules.get(url) === loading) modules.set(url, state);
  }

  function retain(urls: Iterable<string>, renewed: ReadonlySet<string> = new Set()) {
    const active = new Set(urls);
    for (const url of modules.keys()) if (!active.has(url)) modules.delete(url);
    for (const url of active) {
      const current = modules.get(url);
      if (!current) void start(url);
      else if (renewed.has(url) && current.status !== "loaded") void start(url, true);
    }
  }
  function retry(url: string) {
    if (modules.get(url)?.status === "error") void start(url, true);
  }
  return { retain, retry, get: (url: string) => modules.get(url) };
}
