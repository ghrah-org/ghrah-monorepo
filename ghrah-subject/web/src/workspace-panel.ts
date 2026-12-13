import type { PropType } from "vue";
import { defineComponent, h, onMounted, ref } from "vue";
import type { ManagementApi } from "./api.ts";
import { field, fieldValue, more, notice, submit, useCommands, usePage } from "./controls.ts";

export const WorkspacePanel = defineComponent({
  props: {
    api: { type: Object as PropType<ManagementApi>, required: true },
    projectId: { type: String, required: true },
    archived: { type: Boolean, required: true },
  },
  setup(props) {
    const name = ref("");
    const path = ref("");
    const readOnly = ref(false);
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
        writable && h("form", { onSubmit: (event: Event) => submit(event, (data) =>
          command.run("workspace-attach", {
            ...key, name: fieldValue(data, "name"), path: fieldValue(data, "path"), read_only: readOnly.value,
          }, () => { name.value = ""; path.value = ""; readOnly.value = false; }, true)) }, [
          h("label", ["新 Workspace 名称", h("input", {
            name: "name", value: name.value, required: true, disabled: command.busy.value,
            onInput: (event: Event) => { name.value = (event.currentTarget as HTMLInputElement).value; },
          })]),
          h("label", ["本地目录的绝对路径", h("input", {
            name: "path", value: path.value, required: true, disabled: command.busy.value,
            onInput: (event: Event) => { path.value = (event.currentTarget as HTMLInputElement).value; },
          })]),
          h("label", [h("input", {
            type: "checkbox", checked: readOnly.value, disabled: command.busy.value,
            onChange: (event: Event) => { readOnly.value = (event.currentTarget as HTMLInputElement).checked; },
          }), "以只读方式关联"]),
          h("p", "同一项目请选择互不重叠的目录。关联后须单独授予 Agent 权限。"),
          h("button", { type: "submit", disabled: command.busy.value }, "关联目录"),
        ]),
        h("ul", { class: "project-records" }, items.map((workspace) => {
          const id = { ...key, workspace_id: workspace.workspace_id };
          return h("li", { key: `${workspace.workspace_id}:${revision}` }, [
            h("h4", workspace.name),
            h("p", { class: "project-path" }, workspace.path),
            workspace.is_default && h("p", "默认 Workspace"),
            workspace.read_only && h("p", "此 Workspace 只读"),
            !workspace.available && h("p", "目录不可用"),
            writable && h("form", { onSubmit: (event: Event) => submit(event, (data) =>
              command.run("workspace-update", {
                ...id, name: fieldValue(data, "name"), read_only: data.has("read_only"),
                direct_create: data.has("direct_create"),
              })) }, [
              field("Workspace 名称", "name", workspace.name),
              h("label", [h("input", { type: "checkbox", name: "read_only", checked: workspace.read_only }),
                "限制为只读"]),
              h("label", [h("input", { type: "checkbox", name: "direct_create", checked: workspace.direct_create }),
                "允许在已授权的写入目录内直接新建文件"]),
              h("p", "仅适用于新版文件写入工具。覆盖文件或创建父目录仍要申请。只读限制优先。"),
              workspace.read_only && h("p", "解除只读限制后，已保存的 Agent 写入授权将重新生效。"),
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
