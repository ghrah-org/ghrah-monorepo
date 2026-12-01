import type { PropType } from "vue";
import { defineComponent, h } from "vue";
import type { Project } from "./api.ts";
import { field, fieldValue, submit } from "./controls.ts";

export const ProjectSettings = defineComponent({
  props: {
    project: { type: Object as PropType<Project>, required: true },
    busy: { type: Boolean, required: true },
  },
  emits: {
    save: (_name: string, _description: string) => true,
    changeArchive: () => true,
  },
  setup(props, { emit }) {
    return () => {
      const { project } = props;
      return h("section", { class: "project-panel project-settings-panel", "aria-label": "项目详情" }, [
        h("header", { class: "project-panel-header" }, [
          h("h2", project.name),
          project.archived && h("span", { class: "project-status-chip" }, "已归档"),
        ]),
        h("div", { class: "project-settings-section" }, [
          !project.archived && h("form", {
            class: "project-settings-form",
            key: `${project.project_id}:${project.revision}`,
            onSubmit: (event: Event) => submit(event, async (data) => {
              emit("save", fieldValue(data, "name"), fieldValue(data, "description"));
            }),
          }, [
            field("项目名称", "name", project.name),
            h("label", [
              "项目描述", h("textarea", { name: "description", rows: 3, value: project.description }),
            ]),
            h("button", { type: "submit", disabled: props.busy }, "保存项目"),
          ]),
          h("button", {
            type: "button", disabled: props.busy, onClick: () => emit("changeArchive"),
          }, project.archived ? "恢复项目" : "归档项目"),
        ]),
      ]);
    };
  },
});
