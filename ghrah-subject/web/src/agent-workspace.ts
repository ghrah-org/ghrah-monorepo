import type { PropType } from "vue";
import { defineComponent, h, onMounted, onUnmounted, ref, shallowRef } from "vue";
import type {
  AgentWorkspaceConfig, AgentWorkspaceStatus, ManagementApi, Workspace, WorkspaceLocation,
} from "./api.ts";
import { fieldValue, notice, submit, useCommands } from "./controls.ts";

type Grant = "read" | "write" | "remove";
const grantLabels = { read: "只读", write: "读写", remove: "撤销" };

function locationText(mounts: Workspace[], location: WorkspaceLocation | null): string {
  if (!location) return "继承项目默认 Workspace";
  const workspace = mounts.find((item) => item.workspace_id === location.workspace_id);
  if (!workspace) return `挂载已解除 · ${location.workspace_id}/${location.subpath}`;
  return location.subpath === "." ? workspace.name : `${workspace.name} / ${location.subpath}`;
}

function relativePath(value: string): string | null {
  if (value.startsWith("/") || /^[A-Za-z]:/.test(value) || value.includes("\\") ||
      value.split("/").includes("..")) return null;
  return value.split("/").filter((part) => part && part !== ".").join("/") || ".";
}

function savedGrants(config: AgentWorkspaceConfig): Map<string, Grant> {
  const grants = new Map<string, Grant>(config.read_roots.map((path) => [path, "read"]));
  for (const path of config.write_roots) grants.set(path, "write");
  return grants;
}

export const AgentWorkspace = defineComponent({
  props: {
    api: { type: Object as PropType<ManagementApi>, required: true },
    projectId: { type: String, required: true },
    agentId: { type: String, required: true },
    editable: { type: Boolean, required: true },
    runtime: { type: Object as PropType<AgentWorkspaceStatus>, required: true },
    refreshAgent: { type: Function as PropType<() => Promise<void>>, required: true },
  },
  setup(props) {
    const config = shallowRef<AgentWorkspaceConfig | null>(null);
    const mounts = shallowRef<Workspace[]>([]);
    const directoryDraft = ref<WorkspaceLocation | null | undefined>(undefined);
    const grantDraft = shallowRef(new Map<string, Grant>());
    const loading = ref(false);
    const readError = ref("");
    const inputError = ref("");
    const saved = ref("");
    const lifetime = new AbortController();
    onUnmounted(() => lifetime.abort());

    async function load() {
      if (loading.value || lifetime.signal.aborted) return;
      loading.value = true;
      readError.value = "";
      try {
        const { projectId, agentId, api } = props;
        const signal = lifetime.signal;
        const snapshot = await api.agentWorkspace(projectId, agentId, signal);
        const workspaces = [];
        let cursor: string | null = null;
        do {
          const page = await api.workspaces(projectId, cursor, signal);
          if (page.revision !== snapshot.revision) {
            readError.value = "读取期间 Workspace 配置已变化，请重新读取。";
            return;
          }
          workspaces.push(...page.items);
          cursor = page.next;
        } while (cursor !== null && !signal.aborted);
        if (!signal.aborted) {
          mounts.value = workspaces;
          config.value = snapshot;
        }
      } catch {
        if (!lifetime.signal.aborted) readError.value = "无法读取 Agent 的 Workspace 配置。";
      } finally {
        loading.value = false;
      }
    }
    onMounted(() => { void load(); });

    const command = useCommands(props.api, async () => {
      await Promise.all([load(), props.refreshAgent()]);
    });

    function changeGrant(path: string, mode?: Grant) {
      const changes = new Map(grantDraft.value);
      if (mode) changes.set(path, mode);
      else changes.delete(path);
      grantDraft.value = changes;
      inputError.value = "";
      saved.value = "";
    }

    async function save(section: "directory" | "grants") {
      const current = config.value;
      if (!current || !props.editable || loading.value || readError.value) return;
      let override = current.override;
      const reads = new Set(current.read_roots);
      const writes = new Set(current.write_roots);
      if (section === "directory" && directoryDraft.value !== undefined) {
        override = directoryDraft.value;
        if (override) {
          const subpath = relativePath(override.subpath);
          if (subpath === null) {
            inputError.value = "请使用 Workspace 内的相对子目录。";
            return;
          }
          override = { ...override, subpath };
        }
      } else if (section === "grants") {
        for (const [path, mode] of grantDraft.value) {
          if (mode === "remove") reads.delete(path);
          else reads.add(path);
          if (mode === "write") writes.add(path);
          else writes.delete(path);
        }
        if (reads.size > 8 || writes.size > 8) {
          inputError.value = "每个 Agent 最多可配置 8 个读根和 8 个写根。";
          return;
        }
      }
      saved.value = "";
      inputError.value = "";
      await command.run("workspace-agent-configure", {
        project_id: props.projectId, agent_id: props.agentId, expected_revision: current.revision,
        override: override && { ...override }, read_roots: [...reads], write_roots: [...writes],
      }, () => {
        if (section === "directory") directoryDraft.value = undefined;
        else grantDraft.value = new Map();
        saved.value = section === "directory" ? "工作目录配置已保存" : "路径授权已保存";
      });
    }

    function directoryForm(current: AgentWorkspaceConfig, disabled: boolean) {
      const location = directoryDraft.value === undefined ? current.override : directoryDraft.value;
      const workspace_id = location?.workspace_id ?? "";
      const options = mounts.value;
      return h("form", {
        onSubmit: (event: Event) => submit(event, () => save("directory")),
      }, [
        h("label", ["工作目录 Workspace", h("select", {
          value: workspace_id, disabled,
          onChange: (event: Event) => {
            const workspace_id = (event.currentTarget as HTMLSelectElement).value;
            directoryDraft.value = workspace_id ? { workspace_id, subpath: "." } : null;
          },
        }, [
          h("option", { value: "" }, "继承项目默认 Workspace"),
          ...options.map((item) => h("option", { value: item.workspace_id, disabled: !item.available }, item.name)),
          workspace_id && !options.some((item) => item.workspace_id === workspace_id) &&
            h("option", { value: workspace_id, disabled: true }, "挂载已解除"),
        ])]),
        location && h("label", ["工作目录子路径", h("input", {
          value: location.subpath, disabled, maxlength: 4096,
          onInput: (event: Event) => {
            directoryDraft.value = { ...location, subpath: (event.currentTarget as HTMLInputElement).value };
          },
        })]),
        h("button", { type: "submit", disabled: disabled || directoryDraft.value === undefined }, "保存工作目录"),
      ]);
    }

    function grantForm(disabled: boolean) {
      const available = mounts.value.filter((item) => item.available);
      return h("form", { onSubmit: (event: Event) => submit(event, async (data, form) => {
        const mount = available.find((item) => item.workspace_id === fieldValue(data, "mount"));
        const subpath = relativePath(fieldValue(data, "path"));
        if (!mount || subpath === null) {
          inputError.value = "请选择 Workspace，并使用挂载内的相对子目录。";
          return;
        }
        const path = subpath === "." ? mount.path : `${mount.path.replace(/\/$/, "")}/${subpath}`;
        changeGrant(path, fieldValue(data, "grant") === "write" ? "write" : "read");
        form.reset();
      }) }, [
        h("label", ["授权 Workspace", h("select", { name: "mount", required: true, disabled }, [
          h("option", { value: "" }, "选择项目挂载"),
          ...available.map((item) => h("option", { value: item.workspace_id }, item.name)),
        ])]),
        h("label", ["授权子路径", h("input", { name: "path", placeholder: ".", maxlength: 4096, disabled })]),
        h("label", ["权限", h("select", { name: "grant", disabled }, [
          h("option", { value: "read" }, "只读"), h("option", { value: "write" }, "读写"),
        ])]),
        h("button", { type: "submit", disabled: disabled || available.length === 0 }, "加入授权草稿"),
      ]);
    }

    function grantList(current: AgentWorkspaceConfig, disabled: boolean) {
      const known = savedGrants(current);
      const draft = grantDraft.value;
      const paths = [...new Set([...known.keys(), ...draft.keys()])].sort();
      if (!paths.length) return h("p", "暂无显式路径授权。");
      return h("ul", { class: "project-records", "aria-label": "路径授权列表" }, paths.map((path) => {
        const readOnly = mounts.value.some((item) => item.read_only &&
          (path === item.path || path.startsWith(item.path.replace(/\/$/, "") + "/")));
        const prior = known.get(path);
        const change = draft.get(path);
        const current = change ?? prior;
        return h("li", { key: path }, [
          h("code", { class: "project-path" }, path),
          readOnly && h("span", "Workspace 只读，写入授权暂不生效"),
          prior && h("span", `已保存：${grantLabels[prior]}`),
          change && h("span", `待保存：${grantLabels[change]}`),
          props.editable && h("div", { class: "project-agent-actions" }, [
            current === "read" && h("button", { type: "button", disabled,
              onClick: () => changeGrant(path, "write") }, "改为读写"),
            current === "write" && h("button", { type: "button", disabled,
              onClick: () => changeGrant(path, "read") }, "改为只读"),
            prior && current !== "remove" && h("button", { type: "button", disabled,
              onClick: () => changeGrant(path, "remove") }, "撤销授权"),
            change && h("button", { type: "button", disabled, onClick: () => changeGrant(path) }, "取消修改"),
          ]),
        ]);
      }));
    }

    return () => {
      const current = config.value;
      const projectDefault = mounts.value.find((item) => item.is_default);
      const { runtime, editable } = props;
      const disabled = loading.value || command.busy.value || !!readError.value;
      return h("section", {
        class: "project-agent-block project-agent-workspace", "aria-label": "路径授权", "aria-busy": loading.value,
      }, [
        h("h4", "路径授权"),
        h("p", `当前绑定目录 ${runtime.current ?? "未绑定"}`),
        h("p", `首次工具调用可绑定的目录 ${runtime.next_start ?? "未配置"}`),
        runtime.problem && notice(runtime.problem.message),
        notice(readError.value || command.error.value || inputError.value),
        saved.value && h("p", { role: "status" }, saved.value),
        (current || readError.value) && h("button", { type: "button", disabled: loading.value || command.busy.value,
          onClick: () => { void Promise.all([load(), props.refreshAgent()]); } }, "重新读取路径配置"),
        loading.value && h("p", { role: "status" }, "正在读取路径配置…"),
        current && [
          h("p", `项目默认 Workspace ${projectDefault?.name ?? "未配置"}`),
          h("p", `已保存的工作目录配置 ${locationText(mounts.value, current.override)}`),
          editable && directoryForm(current, disabled),
          h("h5", "显式路径授权"),
          grantList(current, disabled),
          editable && [
            h("p", "每次运行只使用当前 Workspace 的授权。切换工作目录需重新启动 Agent，修改授权对后续调用立即生效。"),
            grantForm(disabled),
            h("button", { type: "button", disabled: disabled || !grantDraft.value.size,
              onClick: () => save("grants") }, "保存路径授权"),
          ],
        ],
      ]);
    };
  },
});
