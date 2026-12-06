import type { PropType } from "vue";
import { defineComponent, h, onMounted, ref, shallowRef } from "vue";
import type { ManagementApi } from "./api.ts";
import { field, fieldValue, more, notice, submit, useCommands, usePage } from "./controls.ts";

export const WorkspacePanel = defineComponent({
  props: {
    api: { type: Object as PropType<ManagementApi>, required: true },
    projectId: { type: String, required: true },
    archived: { type: Boolean, required: true },
  },
  setup(props) {
    const allowedRoots = shallowRef<string[] | null>(null);
    const name = ref("");
    const path = ref("");
    const list = usePage(async (cursor, signal) => {
      const result = await props.api.workspaces(props.projectId, cursor, signal, cursor === null);
      if (!signal.aborted && cursor === null) allowedRoots.value = result.allowedRoots;
      return result;
    });
    const command = useCommands(props.api, () => list.read());
    onMounted(() => { void list.read(); });

    return () => {
      const { items, revision, next } = list.data.value;
      const writable = !props.archived && revision !== null;
      const roots = allowedRoots.value;
      const key = { project_id: props.projectId, expected_revision: revision };
      return h("section", { class: "project-panel", "aria-label": "Workspace 管理" }, [
        h("h3", "Workspace 管理"),
        notice(list.error.value || command.error.value),
        roots !== null && h("section", { class: "project-workspace-roots", "aria-label": "允许的目录根" }, [
          h("h4", "允许的目录根"),
          roots.length ? h("ul", roots.map((path) => h("li", { key: path }, h("code", path))))
            : h("p", "当前发行版尚未配置允许的目录根。"),
          h("p", "请输入服务端上已存在的绝对目录。目录须在允许的根内，且与受保护的组件数据互不重叠。"),
          h("p", ["目录范围由发行版清单中的 ", h("code", "settings.subject.workspace_roots"), " 配置。"]),
        ]),
        writable && roots?.length !== 0 && h("form", { onSubmit: (event: Event) => submit(event, (data) =>
          command.run("workspace-attach", {
            ...key, name: fieldValue(data, "name"), path: fieldValue(data, "path"),
          }, () => { name.value = ""; path.value = ""; }, true)) }, [
          h("label", ["新 Workspace 名称", h("input", {
            name: "name", value: name.value, required: true, disabled: command.busy.value,
            onInput: (event: Event) => { name.value = (event.currentTarget as HTMLInputElement).value; },
          })]),
          h("label", ["本地目录的绝对路径", h("input", {
            name: "path", value: path.value, required: true, disabled: command.busy.value,
            onInput: (event: Event) => { path.value = (event.currentTarget as HTMLInputElement).value; },
          })]),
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
