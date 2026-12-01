import type { PropType } from "vue";
import { defineComponent, h, ref } from "vue";
import type { Project } from "./api.ts";
import { fieldValue, notice, submit } from "./controls.ts";

type CreateProject = (name: string, description: string, accepted: () => void) => Promise<void>;

export const ProjectSelector = defineComponent({
  props: {
    projects: { type: Array as PropType<readonly Project[]>, required: true },
    selected: String,
    error: { type: String, required: true },
    busy: { type: Boolean, required: true },
    loading: { type: Boolean, required: true },
    hasMore: { type: Boolean, required: true },
    create: { type: Function as PropType<CreateProject>, required: true },
  },
  emits: {
    select: (id: string) => id.length > 0,
    more: () => true,
  },
  setup(props, { emit }) {
    const dialog = ref<HTMLDialogElement | null>(null);

    return () => [
      h("nav", { class: "project-rail", "aria-label": "项目列表" }, [
        h("ul", { class: "project-list" }, props.projects.map((project) => {
          const label = project.archived ? `${project.name}（已归档）` : project.name;
          return h("li", { key: project.project_id }, [
            h("button", {
              class: "project-item", type: "button",
              title: label, "aria-label": label, "aria-pressed": props.selected === project.project_id,
              onClick: () => emit("select", project.project_id),
            }, [
              h("span", { class: "project-avatar", "aria-hidden": "true" },
                Array.from(project.name).slice(0, 2).join("").toUpperCase()),
            ]),
          ]);
        })),
        props.hasMore && h("button", {
          class: "project-rail-more", type: "button", disabled: props.loading,
          title: "加载更多项目", "aria-label": "加载更多项目", onClick: () => emit("more"),
        }, "…"),
        h("button", {
          class: "project-add", type: "button", title: "新建项目", "aria-label": "新建项目",
          onClick: () => dialog.value?.showModal(),
        }, "+"),
      ]),
      h("dialog", { ref: dialog, class: "project-create-dialog", "aria-label": "创建项目" }, [
        h("header", { class: "project-create-header" }, [
          h("h2", "创建项目"),
          h("button", {
            class: "project-close", type: "button", "aria-label": "关闭创建项目",
            onClick: () => dialog.value?.close(),
          }, "×"),
        ]),
        notice(props.error),
        h("form", {
          class: "project-create-form",
          onSubmit: (event: Event) => submit(event, (data, form) => props.create(
            fieldValue(data, "name"), fieldValue(data, "description"), () => {
              form.reset();
              dialog.value?.close();
            },
          )),
        }, [
          h("label", ["新项目名称", h("input", { name: "name", required: true, autofocus: true })]),
          h("label", ["新项目描述", h("textarea", { name: "description", rows: 3 })]),
          h("button", { type: "submit", disabled: props.busy }, "创建项目"),
        ]),
      ]),
    ];
  },
});
