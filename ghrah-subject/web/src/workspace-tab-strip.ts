import { defineComponent, h, nextTick, onMounted, watch } from "vue";
import type { PropType } from "vue";
import type { WorkspaceTab } from "./workspace-tabs.ts";
import { tabKey } from "./workspace-tabs.ts";
import { projectViews } from "./project-navigation.ts";

export interface TabLabel {
  readonly title: string;
  readonly project: string;
}

export const WorkspaceTabStrip = defineComponent({
  props: {
    tabs: { type: Array as PropType<readonly WorkspaceTab[]>, required: true },
    active: { type: String as PropType<string | null>, default: null },
    panelId: { type: String, required: true },
    tabLabel: { type: Function as PropType<(tab: WorkspaceTab) => TabLabel>, required: true },
    activate: { type: Function as PropType<(tab: WorkspaceTab) => void>, required: true },
    close: { type: Function as PropType<(tab: WorkspaceTab) => void>, required: true },
  },
  setup(props) {
    function activeElement() {
      return document.getElementById(`${props.panelId}-${props.active}`);
    }

    function showActiveTab() {
      activeElement()?.scrollIntoView({ block: "nearest", inline: "nearest" });
    }

    onMounted(showActiveTab);
    watch(() => props.active, showActiveTab, { flush: "post" });

    function focusTab() {
      void nextTick(() => {
        const element = activeElement();
        (element ?? document.getElementById(props.panelId))?.focus();
      });
    }

    function keydown(event: KeyboardEvent, index: number, tab: WorkspaceTab) {
      if (event.key === "Delete") {
        event.preventDefault();
        props.close(tab);
        focusTab();
        return;
      }
      const length = props.tabs.length;
      const next = event.key === "Home" ? 0 : event.key === "End" ? length - 1
        : event.key === "ArrowLeft" ? (index + length - 1) % length
        : event.key === "ArrowRight" ? (index + 1) % length : null;
      if (next === null) return;
      const selected = props.tabs[next];
      if (!selected) return;
      event.preventDefault();
      props.activate(selected);
      focusTab();
    }

    return () => h("div", { class: "workspace-tabs-scroll", role: "tablist", "aria-label": "工作台标签页" },
      props.tabs.map((tab, index) => {
        const key = tabKey(tab);
        const label = props.tabLabel(tab);
        const current = key === props.active;
        const mark = tab.kind === "room" ? "#" : projectViews.find((view) => view.id === tab.kind)?.mark;
        return h("div", { class: ["workspace-tab", current && "workspace-tab--active"], role: "presentation", key }, [
          h("button", {
            id: `${props.panelId}-${key}`, role: "tab", type: "button", "aria-selected": current,
            "aria-controls": props.panelId, title: `${label.title} · ${label.project}`,
            tabindex: current ? 0 : -1,
            onClick: () => props.activate(tab),
            onKeydown: (event: KeyboardEvent) => keydown(event, index, tab),
          }, [
            h("span", { class: "workspace-tab-mark", "aria-hidden": "true" }, mark),
            h("span", { class: "workspace-tab-label" }, label.title),
          ]),
          h("button", {
            class: "workspace-tab-close", type: "button", "aria-label": `关闭标签 ${label.title} · ${label.project}`,
            onClick: () => { props.close(tab); focusTab(); },
          }, "×"),
        ]);
      }));
  },
});
