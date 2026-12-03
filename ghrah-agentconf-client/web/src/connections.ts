import type { ObserverHost, ObserverSettingsPageScope } from "@ghrah/observer-web/host";
import type { PropType } from "vue";
import { defineComponent, h, nextTick, onBeforeUnmount, onMounted, ref } from "vue";
import { configApi } from "./client.ts";
import McpSettings from "./mcp-settings.ts";
import ModelSettings from "./model-settings.ts";
import { connectionsStyles } from "./styles.ts";

export default defineComponent({
  inheritAttrs: false,
  props: {
    host: { type: Object as PropType<ObserverHost>, required: true },
    scope: { type: Object as PropType<ObserverSettingsPageScope>, required: true },
  },
  setup(props) {
    const active = ref<"model" | "mcp">("model");
    const requested = ref<typeof active.value | null>(null);
    const pending = ref(false);
    const dirty = ref(false);
    const mcpAvailable = ref(true);
    const lifetime = new AbortController();
    const stayButton = ref<HTMLButtonElement | null>(null);
    let previousFocus: HTMLElement | null = null;
    const scope: ObserverSettingsPageScope = {
      setDirty(value) { dirty.value = value; props.scope.setDirty(value); },
      setPending(value) { pending.value = value; props.scope.setPending(value); },
    };

    function change(next: typeof active.value) {
      if (pending.value || active.value === next) return;
      if (!dirty.value) {
        active.value = next;
        return;
      }
      previousFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null;
      requested.value = next;
      void nextTick(() => stayButton.value?.focus());
    }

    onMounted(() => {
      void configApi(props.host).call<{ browser_actions?: string[] }>("status", {}, lifetime.signal).then((status) => {
        if (!lifetime.signal.aborted && status.browser_actions) {
          mcpAvailable.value = status.browser_actions.some((action) => action.startsWith("mcp_"));
        }
      }, () => {
        // 各设置页显示其连接状态。
      });
    });
    onBeforeUnmount(() => {
      lifetime.abort();
      scope.setDirty(false);
      scope.setPending(false);
    });

    return () => h("div", { class: "connections" }, [
      h("style", connectionsStyles),
      h("p", { class: "connections-note" }, "这些设置写在本机的 Agentconf 数据库里，所有项目共用。"),
      h("div", { class: "connections-nav", role: "tablist", "aria-label": "连接类型", inert: requested.value !== null },
        (["model", "mcp"] as const).map((name) => h("button", {
          key: name, type: "button", role: "tab", "aria-selected": active.value === name,
          disabled: pending.value || (name === "mcp" && !mcpAvailable.value), onClick: () => change(name),
        }, name === "model" ? "模型" : "MCP"))),
      h(active.value === "model" ? ModelSettings : McpSettings, {
        key: active.value, host: props.host, scope, suspended: requested.value !== null,
      }),
      requested.value && h("section", {
        role: "alertdialog", "aria-label": "未保存的连接更改", class: "connections-switch-confirm",
      }, [
        h("p", "切换连接类型会放弃未保存的更改。"),
        h("button", { ref: stayButton, type: "button", onClick: () => {
          requested.value = null;
          void nextTick(() => previousFocus?.focus());
        } }, "继续编辑"),
        h("button", { type: "button", onClick: () => {
          if (requested.value) active.value = requested.value;
          requested.value = null;
        } }, "放弃更改"),
      ]),
    ]);
  },
});
