import type { ObserverConnectionState, ObserverHost } from "@ghrah/observer-web/host";
import type { PropType } from "vue";
import { Comment, Teleport, defineComponent, h, nextTick, onMounted, onUnmounted, ref, useId } from "vue";
import type { InstanceScope, InstanceSettingsScope, SettingsRoute } from "./settings-contract.ts";
import { instanceStyles } from "./instance-styles.ts";

const nameKey = "ghrah.instance-profile.display-name";
const statusText: Record<ObserverConnectionState, string> = {
  connecting: "正在连接", connected: "已连接", reconnecting: "正在重连",
  disconnected: "已断开", invalid: "目录数据无效",
};

function displayName() {
  try {
    return localStorage.getItem(nameKey)?.trim() || "用户";
  } catch {
    return "用户";
  }
}

export default defineComponent({
  inheritAttrs: false,
  props: {
    host: { type: Object as PropType<ObserverHost>, required: true },
    scope: Object as PropType<InstanceScope>,
  },
  setup(props, { slots }) {
    const connection = props.host.connection;
    const status = ref<ObserverConnectionState>("connecting");
    const name = ref(displayName());
    const edit = ref(false);
    const draft = ref("");
    const popover = ref<"menu" | "connection" | null>(null);
    const settingsOpen = ref(false);
    const settingsRoute = ref<SettingsRoute | null>(null);
    const availableRoutes = ref<readonly SettingsRoute[]>([]);
    const control = ref<HTMLElement | null>(null);
    const menu = ref<HTMLElement | null>(null);
    const nameButton = ref<HTMLButtonElement | null>(null);
    const input = ref<HTMLInputElement | null>(null);
    const action = ref<HTMLButtonElement | null>(null);
    const id = useId();
    let trigger: HTMLElement | null = null;
    let unsubscribe: (() => void) | undefined;

    function close(restoreFocus = false) {
      popover.value = null;
      const last = trigger;
      if (restoreFocus) void nextTick(() => last?.focus());
    }

    function outside(event: PointerEvent) {
      if (event.target instanceof Node && !control.value?.contains(event.target)) close();
    }

    onMounted(() => {
      unsubscribe = connection.subscribe((state) => { status.value = state; });
      document.addEventListener("pointerdown", outside);
    });
    onUnmounted(() => {
      unsubscribe?.();
      document.removeEventListener("pointerdown", outside);
    });

    function menuItems() {
      return Array.from(menu.value?.querySelectorAll<HTMLButtonElement>("button[role=menuitem]:enabled") ?? []);
    }

    function toggle(which: "menu" | "connection", event: Event) {
      if (popover.value === which) return close(true);
      popover.value = which;
      if (event.currentTarget instanceof HTMLElement) trigger = event.currentTarget;
      void nextTick(() => {
        if (which === "menu") menuItems()[0]?.focus();
        else action.value?.focus();
      });
    }

    function keydown(event: KeyboardEvent) {
      if (event.key === "Escape" && popover.value) {
        event.preventDefault();
        close(true);
      } else if (popover.value === "menu"
        && ["Tab", "ArrowUp", "ArrowDown", "Home", "End"].includes(event.key)) {
        event.preventDefault();
        const items = menuItems();
        const current = items.indexOf(document.activeElement as HTMLButtonElement);
        const offset = event.key === "ArrowUp" || event.shiftKey ? -1 : 1;
        const index = event.key === "Home" ? 0 : event.key === "End" ? items.length - 1
          : (current + items.length + offset) % items.length;
        items[index]?.focus();
      }
    }

    function editName() {
      close();
      draft.value = name.value;
      edit.value = true;
      void nextTick(() => { input.value?.focus(); input.value?.select(); });
    }

    function finishName(save: boolean) {
      if (!edit.value) return;
      edit.value = false;
      if (save) {
        name.value = draft.value.trim() || "用户";
        try { localStorage.setItem(nameKey, name.value); } catch { /* Storage can be disabled. */ }
      }
      void nextTick(() => nameButton.value?.focus());
    }

    function dot() {
      return h("span", { class: "instance-status-dot", "data-state": status.value, "aria-hidden": "true" });
    }

    function avatar(withStatus = false) {
      return h("span", { class: "instance-avatar", "aria-hidden": "true" }, [
        "九", withStatus && dot(),
      ]);
    }

    return () => {
      const settings: InstanceSettingsScope = {
        open: settingsOpen.value,
        route: settingsRoute.value,
        target: props.scope?.settingsTarget,
        appearance: props.scope?.appearance,
        close() {
          settingsOpen.value = false;
          const last = trigger;
          void nextTick(() => last?.focus());
        },
        setAvailable(routes) { availableRoutes.value = routes; },
      };
      const view = slots.settings?.(settings);
      const hasSettings = view?.some((node) => node.type !== Comment) ?? false;
      const entries = [
        { slot: "user", label: "用户设置", glyph: "◉", enabled: true },
        { slot: "agent-templates", label: "Agent 模板设置", glyph: "◆",
          enabled: hasSettings && availableRoutes.value.includes("agent-templates") },
        { slot: "ability", label: "能力管理", glyph: "◇",
          enabled: hasSettings && availableRoutes.value.includes("ability") },
        { slot: "connections", label: "模型与 MCP 管理", glyph: "⇄",
          enabled: hasSettings && availableRoutes.value.includes("connections") },
        { slot: "storage", label: "目录与存储", glyph: "▤",
          enabled: hasSettings && availableRoutes.value.includes("storage") },
        { slot: "system", label: "系统设置", glyph: "⚙", enabled: hasSettings },
      ] as const;
      const menuTrigger = {
        type: "button", "aria-label": "打开实例管理", "aria-haspopup": "menu",
        "aria-expanded": popover.value === "menu", "aria-controls": id + "-menu",
        onClick: (event: MouseEvent) => toggle("menu", event),
      };
      const content = h("div", { ref: control, class: "instance-profile-control", onKeydown: keydown }, [
        h("style", instanceStyles),
        h("button", { class: "instance-avatar-button", ...menuTrigger }, [avatar(true)]),
        h("div", { class: "instance-profile-copy" }, [
          edit.value ? h("form", {
            onSubmit: (event: SubmitEvent) => { event.preventDefault(); finishName(true); },
          }, [h("input", {
            ref: input, class: "instance-name-input", "aria-label": "用户显示名称", value: draft.value, maxlength: 32,
            onInput: (event: Event) => {
              if (event.currentTarget instanceof HTMLInputElement) draft.value = event.currentTarget.value;
            },
            onBlur: () => finishName(true),
            onKeydown: (event: KeyboardEvent) => {
              if (event.key === "Escape" && !event.isComposing) {
                event.preventDefault();
                finishName(false);
              }
            },
          })]) : h("button", { ref: nameButton, type: "button", class: "instance-display-name", onClick: editName }, name.value),
          h("button", {
            type: "button", class: "instance-address", title: connection.url,
            "aria-label": "连接详情", "aria-expanded": popover.value === "connection", "aria-controls": id + "-connection",
            onClick: (event: MouseEvent) => toggle("connection", event),
          }, [dot(), h("span", connection.url)]),
          h("span", { class: "instance-sr-only", role: "status" }, statusText[status.value]),
        ]),
        h("button", { class: "instance-menu-trigger", ...menuTrigger }, [h("span", { "aria-hidden": "true" }, "⚙")]),
        popover.value === "menu" && h("div", { class: "instance-menu", id: id + "-menu" }, [
          h("header", { class: "instance-menu-header" }, [
            avatar(),
            h("div", { class: "instance-menu-identity" }, [
              h("span", { class: "instance-menu-name" }, name.value),
              h("span", { class: "instance-menu-status" }, [
                dot(), h("span", { class: "instance-menu-state" }, statusText[status.value]),
                h("code", { title: connection.url }, connection.url),
              ]),
            ]),
          ]),
          h("div", { class: "instance-menu-list", role: "menu", ref: menu, "aria-label": "实例管理" },
            entries.flatMap(({ slot, label, glyph, enabled }) => [
              slot === "system" && h("div", { class: "instance-menu-separator", role: "separator" }),
              h("button", {
                key: slot, type: "button", role: "menuitem", class: "instance-menu-item", disabled: !enabled, tabindex: -1,
                onClick: () => {
                  if (slot === "user") editName();
                  else {
                    settingsRoute.value = slot === "system" ? null : slot;
                    settingsOpen.value = true;
                    close();
                  }
                },
              }, [
                h("span", { class: "instance-menu-glyph", "aria-hidden": "true" }, glyph),
                h("span", { class: "instance-menu-label" }, label),
              ]),
            ])),
        ]),
        popover.value === "connection" && h("section", {
          class: "instance-connection-popover", id: id + "-connection", "aria-label": "连接详情",
        }, [
          h("strong", { class: "instance-connection-heading" }, [dot(), statusText[status.value]]),
          h("code", connection.url),
          h("button", {
            ref: action, type: "button", class: "instance-connection-action",
            onClick: () => {
              if (status.value === "disconnected") connection.connect();
              else connection.disconnect();
            },
          }, status.value === "disconnected" ? "连接" : "断开连接"),
        ]),
        ...(view ?? []),
      ]);
      if (!props.scope) return content;
      return props.scope.target ? h(Teleport, { to: props.scope.target }, [content]) : null;
    };
  },
});
