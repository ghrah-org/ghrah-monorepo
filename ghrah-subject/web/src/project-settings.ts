import type { PropType } from "vue";
import { defineComponent, h, useId } from "vue";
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
    const dangerTitle = useId();

    return () => {
      const { project } = props;
      return h("div", { class: "project-panel project-settings-panel" }, [
        h("section", { class: "project-settings-details", "aria-label": "项目详情" }, [
          h("header", { class: "project-panel-header" }, [
            h("h2", project.name),
            project.archived && h("span", { class: "project-status-chip" }, "已归档"),
          ]),
          !project.archived && h("div", { class: "project-settings-section" }, [
            h("form", {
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
          ]),
        ]),
        h("section", { class: "project-danger-zone", "aria-labelledby": dangerTitle }, [
          h("h3", { id: dangerTitle }, "危险区域"),
          h("div", { class: "project-danger-row" }, [
            h("p", project.archived
              ? "恢复后可以重新编辑项目，并在未归档的 Room 中发言。"
              : "归档会暂停项目编辑和 Room 发言，保留项目数据和外部 Workspace 文件。"),
            h("button", {
              type: "button", class: !project.archived && "project-danger-action",
              disabled: props.busy, onClick: () => emit("changeArchive"),
            }, project.archived ? "恢复项目" : "归档项目"),
          ]),
          h("div", { class: "project-danger-row" }, [
            h("p", "当前版本暂未提供永久删除。"),
            h("button", { type: "button", class: "project-danger-action", disabled: true }, "永久删除 Project"),
          ]),
        ]),
      ]);
    };
  },
});
