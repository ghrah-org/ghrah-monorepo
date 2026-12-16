import type { PropType } from "vue";
import { defineComponent, h, onMounted, ref } from "vue";
import type { ManagementApi } from "./api.ts";
import { fieldValue, more, notice, submit, useCommands, usePage } from "./controls.ts";

const FOLDER = "M3 7.5A2.5 2.5 0 0 1 5.5 5h3.2l1.8 2h8A2.5 2.5 0 0 1 21 9.5v8A2.5 2.5 0 0 1 18.5 20h-13A2.5 2.5 0 0 1 3 17.5v-10Z";

function folderMark(size: number, off = false) {
  return h("svg", {
    width: size, height: size, viewBox: "0 0 24 24", fill: "none", stroke: "currentColor",
    "stroke-width": "1.7", "stroke-linecap": "round", "stroke-linejoin": "round", "aria-hidden": "true",
  }, [
    h("path", { d: FOLDER }),
    off && h("path", { d: "M4 4l16 16" }),
  ]);
}

function attachMark() {
  return h("svg", {
    width: 16, height: 16, viewBox: "0 0 24 24", fill: "none", stroke: "currentColor",
    "stroke-width": "1.8", "stroke-linecap": "round", "stroke-linejoin": "round", "aria-hidden": "true",
  }, [h("path", { d: FOLDER }), h("path", { d: "M12 11v6M9 14h6" })]);
}

function infoMark() {
  return h("svg", {
    width: 13, height: 13, viewBox: "0 0 24 24", fill: "none", stroke: "currentColor",
    "stroke-width": "1.8", "stroke-linecap": "round", "aria-hidden": "true",
  }, [h("circle", { cx: 12, cy: 12, r: 9 }), h("path", { d: "M12 11v5M12 7.6v.2" })]);
}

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
    const nameInput = ref<HTMLInputElement | null>(null);
    const list = usePage((cursor, signal) => props.api.workspaces(props.projectId, cursor, signal));
    const command = useCommands(props.api, () => list.read());
    onMounted(() => { void list.read(); });

    return () => {
      const { items, revision, next } = list.data.value;
      const writable = !props.archived && revision !== null;
      const key = { project_id: props.projectId, expected_revision: revision };
      const empty = !items.length && !list.loading.value && !list.error.value;
      const count = `${items.length}${next === null ? "" : "+"}`;
      return h("section", { class: "project-panel workspace-panel", "aria-label": "Workspace 管理" }, [
        h("header", { class: "ws-page-head" }, [
          h("div", { class: "ws-page-heading" }, [
            h("h2", { class: "ws-page-title" }, [
              h("span", { class: "ws-page-mark" }, folderMark(18)),
              "Workspace 管理",
            ]),
            h("p", { class: "ws-page-sub" },
              "把服务端已有目录关联到项目，作为 Agent 的工作区；同一个项目可以关联多个目录。"),
          ]),
          items.length > 0 && h("span", { class: "ws-page-count" }, [h("b", count), " 个 Workspace"]),
        ]),
        notice(list.error.value || command.error.value),
        writable && h("form", {
          class: "ws-attach",
          onSubmit: (event: Event) => submit(event, (data) =>
            command.run("workspace-attach", {
              ...key, name: fieldValue(data, "name"), path: fieldValue(data, "path"), read_only: readOnly.value,
            }, () => { name.value = ""; path.value = ""; readOnly.value = false; }, true)),
        }, [
          h("header", { class: "ws-card-head" }, [
            h("span", { class: "ws-card-icon" }, attachMark()),
            h("div", [
              h("h3", "关联新的目录"),
              h("p", "填写名称，并指定服务端上已有目录的绝对路径。"),
            ]),
          ]),
          h("div", { class: "ws-attach-grid" }, [
            h("label", { class: "ws-field" }, [
              "新 Workspace 名称",
              h("input", {
                ref: nameInput, name: "name", value: name.value, required: true,
                autocomplete: "off", placeholder: "例如：项目主目录", disabled: command.busy.value,
                onInput: (event: Event) => { name.value = (event.currentTarget as HTMLInputElement).value; },
              }),
            ]),
            h("label", { class: "ws-field" }, [
              "本地目录的绝对路径",
              h("input", {
                name: "path", value: path.value, required: true, autocomplete: "off", spellcheck: "false",
                placeholder: "例如：D:\\codeWorkSpace\\ghrah-project", disabled: command.busy.value,
                onInput: (event: Event) => { path.value = (event.currentTarget as HTMLInputElement).value; },
              }),
            ]),
            h("button", { class: "ws-btn ws-btn-primary", type: "submit", disabled: command.busy.value }, "关联目录"),
          ]),
          h("label", { class: "ws-option" }, [h("input", {
            type: "checkbox", checked: readOnly.value, disabled: command.busy.value,
            onChange: (event: Event) => { readOnly.value = (event.currentTarget as HTMLInputElement).checked; },
          }), "以只读方式关联"]),
          h("p", { class: "ws-hint" }, [
            infoMark(),
            h("span", "同一项目请选择互不重叠的目录，避开受保护的位置。Agent 读写权限在关联后单独授予。"),
          ]),
        ]),
        items.length > 0 && h("section", { class: "ws-list-section", "aria-label": "已关联目录" }, [
          h("header", { class: "ws-list-head" }, [
            h("h3", "已关联目录"),
            h("span", { class: "ws-count-chip" }, String(items.length)),
          ]),
          h("ul", { class: "ws-list" }, items.map((workspace) => {
            const id = { ...key, workspace_id: workspace.workspace_id };
            return h("li", {
              key: `${workspace.workspace_id}:${revision}`, class: "ws-card",
              "data-unavailable": workspace.available ? undefined : "",
            }, [
              h("span", { class: "ws-lead" }, folderMark(17, !workspace.available)),
              h("div", { class: "ws-main" }, [
                h("div", { class: "ws-title-row" }, [
                  h("h4", { class: "ws-name" }, workspace.name),
                  workspace.is_default && h("span", { class: "ws-badge ws-badge-default" }, "默认 Workspace"),
                  workspace.read_only && h("span", { class: "ws-badge" }, "此 Workspace 只读"),
                  !workspace.available && h("span", { class: "ws-badge ws-badge-danger" }, "目录不可用"),
                ]),
                h("p", { class: "ws-path" }, [folderMark(11), h("span", workspace.path)]),
              ]),
              writable && h("div", { class: "ws-actions" }, [
                h("form", {
                  class: "ws-rename",
                  onSubmit: (event: Event) => submit(event, (data) =>
                    command.run("workspace-update", {
                      ...id, name: fieldValue(data, "name"), read_only: data.has("read_only"),
                      direct_create: data.has("direct_create"),
                    })),
                }, [
                  h("label", { class: "ws-visually-hidden", for: `ws-name-${workspace.workspace_id}` }, "Workspace 名称"),
                  h("input", {
                    id: `ws-name-${workspace.workspace_id}`, name: "name", value: workspace.name,
                    autocomplete: "off", disabled: command.busy.value,
                  }),
                  h("button", { class: "ws-btn ws-btn-sm", type: "submit", disabled: command.busy.value }, "保存 Workspace"),
                  h("div", { class: "ws-permissions" }, [
                    h("label", { class: "ws-option" }, [h("input", {
                      type: "checkbox", name: "read_only", checked: workspace.read_only, disabled: command.busy.value,
                    }), "限制为只读"]),
                    h("label", { class: "ws-option" }, [h("input", {
                      type: "checkbox", name: "direct_create", checked: workspace.direct_create, disabled: command.busy.value,
                    }), "允许在已授权的写入目录内直接新建文件"]),
                  ]),
                  h("p", { class: "ws-hint" }, "仅适用于新版文件写入工具。覆盖文件或创建父目录仍要申请。只读限制优先。"),
                  workspace.read_only && h("p", { class: "ws-hint" }, "解除只读限制后，已保存的 Agent 写入授权将重新生效。"),
                ]),
                h("span", { class: "ws-actions-spacer" }),
                workspace.available && !workspace.is_default && h("button", {
                  class: "ws-btn ws-btn-sm ws-btn-ghost", type: "button", disabled: command.busy.value,
                  onClick: () => command.run("workspace-set-default", id),
                }, "设为默认"),
                workspace.is_default && h("button", {
                  class: "ws-btn ws-btn-sm ws-btn-ghost", type: "button", disabled: command.busy.value,
                  onClick: () => command.run("workspace-set-default", { ...key, workspace_id: null }),
                }, "取消默认"),
                h("form", {
                  class: "ws-detach",
                  onSubmit: (event: Event) => submit(event, (data) =>
                    command.run("workspace-detach", { ...id, replacement_id: fieldValue(data, "next") || null })),
                }, [
                  workspace.is_default && h("label", {
                    class: "ws-visually-hidden", for: `ws-next-${workspace.workspace_id}`,
                  }, "解除后的默认 Workspace"),
                  workspace.is_default && h("select", {
                    id: `ws-next-${workspace.workspace_id}`, name: "next", disabled: command.busy.value,
                  }, [
                    h("option", { value: "" }, "无默认 Workspace"),
                    ...items.filter((option) => option.available && option.workspace_id !== workspace.workspace_id)
                      .map((option) => h("option", { value: option.workspace_id }, option.name)),
                  ]),
                  h("button", {
                    class: "ws-btn ws-btn-sm ws-btn-danger", type: "submit", disabled: command.busy.value,
                  }, "解除关联"),
                ]),
              ]),
            ]);
          })),
        ]),
        empty && h("div", { class: "ws-empty" }, [
          h("span", { class: "ws-empty-icon" }, folderMark(21)),
          h("h3", "暂无 Workspace"),
          h("p", writable
            ? "还没有关联任何目录。在上方填写名称与绝对路径，为项目关联第一个 Workspace。"
            : "这个项目还没有关联 Workspace。"),
          writable && h("button", {
            class: "ws-btn ws-btn-sm", type: "button",
            onClick: () => nameInput.value?.focus(),
          }, "去填写名称"),
        ]),
        next !== null && h("div", { class: "ws-more" }, [
          more(true, list.loading.value, () => list.read(true)),
        ]),
      ]);
    };
  },
});