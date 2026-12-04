import type { ObserverHost, ObserverSettingsPageScope } from "@ghrah/observer-web/host";
import type { PropType } from "vue";
import { Comment, Teleport, defineComponent, h, nextTick, onBeforeUnmount, ref, watch } from "vue";
import type { InstanceSettingsScope, SettingsRoute } from "./settings-contract.ts";
import { settingsStyles } from "./settings-styles.ts";
import { StorageSettingsPage } from "./storage-settings.ts";

const pages = [
  { id: "general", title: "通用", mark: "G" },
  { id: "agent-templates", title: "Agent 模板", mark: "A" },
  { id: "ability", title: "Ability 配置", mark: "A" },
  { id: "connections", title: "模型与 MCP", mark: "C" },
  { id: "storage", title: "目录与存储", mark: "D" },
  { id: "plugins", title: "插件", mark: "P" },
  { id: "tasks", title: "任务归因", mark: "T" },
  { id: "archived", title: "已归档资源", mark: "A" },
] as const;

function isRoute(value: string): value is SettingsRoute {
  return value === "agent-templates" || value === "ability" || value === "connections" || value === "storage";
}

export default defineComponent({
  inheritAttrs: false,
  props: {
    host: { type: Object as PropType<ObserverHost>, required: true },
    scope: { type: Object as PropType<InstanceSettingsScope>, required: true },
  },
  setup(props, { slots }) {
    const dialog = ref<HTMLDialogElement | null>(null);
    const closeButton = ref<HTMLButtonElement | null>(null);
    const stayButton = ref<HTMLButtonElement | null>(null);
    const content = ref<HTMLElement | null>(null);
    const route = ref<SettingsRoute>("agent-templates");
    const confirm = ref<{ route: SettingsRoute | null; focus: HTMLElement | null } | null>(null);
    const guards = {
      "agent-templates": { dirty: ref(false), pending: ref(false) },
      ability: { dirty: ref(false), pending: ref(false) },
      connections: { dirty: ref(false), pending: ref(false) },
      storage: { dirty: ref(false), pending: ref(false) },
    };
    const scopes = Object.fromEntries(Object.entries(guards).map(([id, guard]) => [id, {
      setDirty(value: boolean) { guard.dirty.value = value; },
      setPending(value: boolean) { guard.pending.value = value; },
    }])) as Record<SettingsRoute, ObserverSettingsPageScope>;
    let reported: string | undefined;
    let active: SettingsRoute | undefined;
    let pageFocus: HTMLElement | null = null;

    watch(() => props.scope.open, (open) => {
      if (open && props.scope.route) route.value = props.scope.route;
      if (!open) confirm.value = null;
    }, { flush: "sync", immediate: true });
    watch([() => props.scope.open, dialog], ([open, element]) => {
      if (open && element && !element.open) {
        element.showModal();
        closeButton.value?.focus();
      } else if (!open && element?.open) {
        element.close();
      }
    }, { flush: "post" });

    function leave(next: SettingsRoute | null) {
      confirm.value = null;
      pageFocus = null;
      if (next) {
        route.value = next;
        if (content.value) content.value.scrollTop = 0;
      } else {
        props.scope.close();
      }
    }

    function request(next: SettingsRoute | null) {
      if (next === active || (active && guards[active].pending.value)) return;
      if (active && guards[active].dirty.value) {
        confirm.value = { route: next, focus: pageFocus };
        void nextTick(() => stayButton.value?.focus());
      } else {
        leave(next);
      }
    }

    function stay() {
      const previous = confirm.value?.focus;
      confirm.value = null;
      void nextTick(() => (previous ?? closeButton.value)?.focus());
    }

    onBeforeUnmount(() => { if (props.scope.open) props.scope.close(); });

    return () => {
      const views = pages.flatMap(({ id }) => {
        if (!isRoute(id)) return [];
        const view = id === "storage" ? [h(StorageSettingsPage, { host: props.host })] : slots[id]?.(scopes[id]);
        return view?.some((vnode) => vnode.type !== Comment) ? [{ id, view }] : [];
      });
      const available = views.map(({ id }) => id);
      const key = available.join(",");
      if (reported !== key) {
        reported = key;
        void nextTick(() => {
          if (reported === key) props.scope.setAvailable(available);
        });
      }
      const selected = views.find(({ id }) => id === route.value) ?? views[0];
      if (active !== selected?.id && confirm.value) {
        void nextTick(() => { confirm.value = null; });
      }
      active = selected?.id;
      if (props.scope.open && active && active !== route.value) {
        const previous = route.value;
        const fallback = active;
        void nextTick(() => {
          if (route.value === previous && active === fallback) {
            route.value = fallback;
            confirm.value = null;
            pageFocus = null;
          }
        });
      }
      const pending = active ? guards[active].pending.value : false;

      return h(Teleport, { to: "body" }, [h("dialog", {
        ref: dialog, class: "instance-settings-dialog", "aria-label": "实例设置",
        onCancel: (event: Event) => {
          event.preventDefault();
          if (confirm.value) stay();
          else request(null);
        },
      }, [
        h("style", settingsStyles),
        h("div", { class: "instance-settings-layout", inert: confirm.value !== null }, [
          h("aside", { class: "instance-settings-sidebar" }, [
            h("div", { class: "instance-settings-heading" }, [
              h("span", { class: "instance-settings-brand", "aria-hidden": "true" }, "G"),
              h("div", [h("span", "GHRAH"), h("strong", "实例设置")]),
            ]),
            h("nav", { class: "instance-settings-nav", "aria-label": "实例设置导航" }, pages.map(({ id, title, mark }) =>
              h("button", {
                key: id, type: "button", "aria-current": id === active ? "page" : undefined,
                disabled: !isRoute(id) || !available.includes(id) || pending,
                onClick: () => { if (isRoute(id)) request(id); },
              }, [h("span", { "aria-hidden": "true" }, mark), title]))),
          ]),
          h("div", { class: "instance-settings-main" }, [
            h("header", { class: "instance-settings-toolbar" }, [
              h("div", [
                h("span", "当前实例"),
                h("h1", pages.find(({ id }) => id === active)?.title ?? "实例设置"),
              ]),
              h("button", {
                ref: closeButton, type: "button", disabled: pending, "aria-label": "关闭实例设置",
                onClick: () => request(null),
              }, [h("span", { "aria-hidden": "true" }, "×"), h("small", "ESC")]),
            ]),
            h("div", {
              ref: content, class: ["instance-settings-content", { "is-ability": active === "ability" }],
              onFocusin: (event: FocusEvent) => {
                if (event.target instanceof HTMLElement) pageFocus = event.target;
              },
            }, props.scope.open ? selected?.view ?? [h("p", { role: "status" }, "当前没有可用的设置页面。")] : []),
          ]),
        ]),
        confirm.value && h("div", { class: "instance-settings-scrim" }, [
          h("section", { role: "alertdialog", "aria-label": "未保存的更改", "aria-modal": "true" }, [
            h("h2", "未保存的更改"),
            h("p", "离开此页面将放弃未保存的更改。"),
            h("div", [
              h("button", { ref: stayButton, type: "button", onClick: stay }, "继续编辑"),
              h("button", { type: "button", onClick: () => leave(confirm.value?.route ?? null) }, "放弃更改"),
            ]),
          ]),
        ]),
      ])]);
    };
  },
});
