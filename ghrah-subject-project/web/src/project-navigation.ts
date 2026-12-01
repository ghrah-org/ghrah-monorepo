import { h } from "vue";

const views = [
  { id: "settings", title: "项目设置", mark: "▣" },
  { id: "rooms", title: "Room 管理", mark: "▤" },
  { id: "workspaces", title: "Workspace 管理", mark: "◇" },
] as const;

export type ProjectView = typeof views[number]["id"];

export function projectNavigation(name: string, active: ProjectView, select: (view: ProjectView) => void) {
  return h("nav", { class: "project-navigation", "aria-label": "项目管理视图" }, [
    h("p", { class: "project-navigation-name", title: name }, name),
    h("ul", views.map((view) => h("li", { key: view.id }, [
      h("button", {
        class: "project-navigation-row", type: "button",
        "aria-pressed": active === view.id, onClick: () => select(view.id),
      }, [h("span", { class: "project-navigation-mark", "aria-hidden": "true" }, view.mark), view.title]),
    ]))),
  ]);
}
