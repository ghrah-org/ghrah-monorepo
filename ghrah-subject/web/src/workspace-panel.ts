import type { PropType } from "vue";
import { defineComponent, h, onMounted } from "vue";
import type { ManagementApi } from "./api.ts";
import { field, fieldValue, more, notice, submit, useCommands, usePage } from "./controls.ts";

export const WorkspacePanel = defineComponent({
  props: {
    api: { type: Object as PropType<ManagementApi>, required: true },
    projectId: { type: String, required: true },
    archived: { type: Boolean, required: true },
  },
  setup(props) {
    const list = usePage((cursor, signal) => props.api.workspaces(props.projectId, cursor, signal));
    const command = useCommands(props.api, () => list.read());
    onMounted(() => { void list.read(); });

    return () => {
      const { items, revision, next } = list.data.value;
      const writable = !props.archived && revision !== null;
      const key = { project_id: props.projectId, expected_revision: revision };
      return h("section", { class: "project-panel", "aria-label": "Workspace 管理" }, [
        h("h3", "Workspace 管理"),
        notice(list.error.value || command.error.value),
        writable && h("form", { onSubmit: (event: Event) => submit(event, (data, form) =>
          command.run("workspace-attach", {
            ...key, name: fieldValue(data, "name"), path: fieldValue(data, "path"),
          }, () => form.reset(), true)) }, [
          field("新 Workspace 名称", "name"),
          field("本地目录的绝对路径", "path"),
          h("button", { type: "submit", disabled: command.busy.value }, "关联目录"),
        ]),
        h("ul", { class: "project-records" }, items.map((workspace) => {
          const id = { ...key, workspace_id: workspace.workspace_id };
          return h("li", { key: `${workspace.workspace_id}:${revision}` }, [
            h("h4", workspace.name),
            h("p", { class: "project-path" }, workspace.path),
            workspace.is_default && h("p", "默认 Workspace"),
            !workspace.available && h("p", "目录不可用"),
            writable && h("form", { onSubmit: (event: Event) => submit(event, (data) =>
              command.run("workspace-update", { ...id, name: fieldValue(data, "name") })) }, [
              field("Workspace 名称", "name", workspace.name),
              h("button", { type: "submit", disabled: command.busy.value }, "保存 Workspace"),
            ]),
            writable && workspace.available && !workspace.is_default && h("button", {
              type: "button", disabled: command.busy.value,
              onClick: () => command.run("workspace-set-default", id),
            }, "设为默认"),
            writable && workspace.is_default && h("button", {
              type: "button", disabled: command.busy.value,
              onClick: () => command.run("workspace-set-default", { ...key, workspace_id: null }),
            }, "取消默认"),
            writable && h("form", { onSubmit: (event: Event) => submit(event, (data) =>
              command.run("workspace-detach", { ...id, replacement_id: fieldValue(data, "next") || null })) }, [
              workspace.is_default && h("label", [
                "解除后的默认 Workspace",
                h("select", { name: "next" }, [
                  h("option", { value: "" }, "无默认 Workspace"),
                  ...items.filter((option) => option.available && option.workspace_id !== workspace.workspace_id)
                    .map((option) => h("option", { value: option.workspace_id }, option.name)),
                ]),
              ]),
              h("button", { type: "submit", disabled: command.busy.value }, "解除关联"),
            ]),
          ]);
        })),
        !list.loading.value && !list.error.value && !items.length && h("p", "暂无 Workspace"),
        more(next !== null, list.loading.value, () => list.read(true)),
      ]);
    };
  },
});
