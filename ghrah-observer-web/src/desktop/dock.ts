import { h } from "vue";
import { icon } from "./art.ts";
import { t } from "./locale.ts";
import type { Entry, Actions } from "./entries.ts";
import { badge } from "./badge.ts";

export function dock(entries: Entry[], actions: Actions, front: string | undefined,
  expanded: boolean, toggle: (e: MouseEvent) => void) {
  return h("nav", { class: "obs-dock", "aria-label": "Dock" }, [
    h("button", { "aria-label": t.launcher, title: t.launcher, "aria-controls": "obs-launcher",
      "aria-expanded": expanded, onClick: toggle },
    [h("span", { class: "obs-badge grid" }, [icon("launcher")])]),
    ...entries.map(item => h("button", {
      key: item.key, title: item.title, "aria-label": item.title, disabled: actions.disabled(item),
      class: { active: !!front && front === item.frame?.id, running: !!item.app },
      onClick: () => actions.toggle(item),
    }, [badge(item)])),
  ]);
}
