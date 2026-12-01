import { createApp, h, markRaw, onUnmounted, ref, shallowRef } from "/shell/vue.js";

const host = Object.freeze({
  async request(path, method = "GET") {
    const response = await fetch(path, { method, cache: "no-store" });
    if (!response.ok) {
      throw new Error((await response.json()).error);
    }
    return response.json();
  },
});

createApp({
  setup() {
    const status = ref("正在连接");
    const rendered = shallowRef([]);
    const modules = new Map();
    let active = [];
    const source = new EventSource("/observer/events");

    function renderActive() {
      rendered.value = active.map((node) => ({
        key: node.key,
        state: modules.get(node.key),
      }));
    }

    async function load(node) {
      const state = { component: null, error: false };
      modules.set(node.key, state);
      try {
        const module = await import(node.module);
        state.component = markRaw(module.default);
      } catch {
        state.error = true;
      }
      if (modules.get(node.key) === state) renderActive();
    }

    source.onmessage = ({ data }) => {
      const snapshot = JSON.parse(data);
      if (snapshot.schema !== 1) {
        status.value = "目录版本不兼容";
        return;
      }
      status.value = "已连接";
      active = snapshot.nodes
        .filter((node) => node.slot === "main")
        .map((node) => ({ ...node, key: JSON.stringify([node.id, node.owner]) }));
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
    onUnmounted(() => source.close());

    return () =>
      h("div", { class: "observer" }, [
        h("header", { class: "masthead" }, [
          h("h1", "Observer"),
          h("span", { class: "status", role: "status" }, status.value),
        ]),
        h(
          "main",
          rendered.value.length
            ? rendered.value.map(({ key, state }) =>
                state.component
                  ? h(state.component, { key, host })
                  : h("p", { key, class: "empty" }, state.error ? "无法加载构件" : "正在加载构件"),
              )
            : [h("p", { class: "empty" }, "暂无可用构件")],
        ),
      ]);
  },
}).mount("#app");
