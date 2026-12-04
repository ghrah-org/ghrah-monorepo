import type { PropType } from "vue";
import { defineComponent, h } from "vue";
import type { Project, RestartPolicy } from "./api.ts";
import { field, fieldValue, submit } from "./controls.ts";

export const ProjectSettings = defineComponent({
  props: {
    project: { type: Object as PropType<Project>, required: true },
    busy: { type: Boolean, required: true },
  },
  emits: {
    save: (_name: string, _description: string, _onRestart?: RestartPolicy) => true,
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
              const policy = fieldValue(data, "onRestart");
              emit("save", fieldValue(data, "name"), fieldValue(data, "description"),
                policy === "resume" || policy === "pause" || policy === "drop" ? policy : undefined);
            }),
          }, [
            field("项目名称", "name", project.name),
            h("label", [
              "项目描述", h("textarea", { name: "description", rows: 3, value: project.description }),
            ]),
            project.agent_management && h("label", [
              "重启时 Agent 恢复策略",
              h("select", { name: "onRestart", value: project.on_restart }, [
                h("option", { value: "resume" }, "恢复期望运行的 Agent"),
                h("option", { value: "pause" }, "暂停，等待手动启动"),
                h("option", { value: "drop" }, "跳过本次恢复"),
              ]),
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
