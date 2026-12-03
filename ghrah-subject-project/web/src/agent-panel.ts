import type { ObserverHost } from "@ghrah/observer-web/host";
import type { PropType } from "vue";
import { defineComponent, h, onMounted, onUnmounted, ref, shallowRef, useId } from "vue";
import { AgentCreation } from "./agent-creation.ts";
import type { ManagementApi, ProjectAgent } from "./api.ts";
import { field, fieldValue, more, notice, submit, useCommands, usePage } from "./controls.ts";
import { templatesApi } from "./template-client.ts";

interface Detail extends ProjectAgent {
  core: { config_revision: number; model_endpoint: string | null; system_prompt: string } | null;
  runtime: { phase: string; instance_id: string | null; error: string | null };
  workspace: { current: string | null; next_start: string | null; problem: { message: string } | null };
}

const phases: Record<string, string> = {
  disabled: "已停止", ready: "运行中", failed: "启动或运行失败", unavailable: "运行状态暂不可用",
  starting: "启动中", stopping: "正在停止",
};

export const AgentPanel = defineComponent({
  props: {
    host: { type: Object as PropType<ObserverHost>, required: true },
    api: { type: Object as PropType<ManagementApi>, required: true },
    projectId: { type: String, required: true },
    archived: { type: Boolean, required: true },
  },
  setup(props) {
    const list = usePage((cursor, signal) => props.api.agents(props.projectId, cursor, signal));
    const detail = shallowRef<Detail | null>(null);
    const selected = ref<string | null>(null);
    const error = ref("");
    const creating = ref(false);
    const names = shallowRef<string[] | null>(null);
    const listId = "agent-model-options-" + useId();
    let reading: AbortController | undefined;
    let catalog: AbortController | undefined;

    function readEndpoints() {
      catalog?.abort();
      names.value = null;
      const request = new AbortController();
      catalog = request;
      void templatesApi(props.host).endpoints(request.signal).then((options) => {
        if (!request.signal.aborted) names.value = options;
      }, () => {
        if (!request.signal.aborted) names.value = null;
      });
    }

    async function readDetail() {
      reading?.abort();
      if (!selected.value) return;
      error.value = "";
      const load = new AbortController();
      reading = load;
      try {
        const value = await props.api.call("project-agent-get", {
          project_id: props.projectId, agent_id: selected.value,
        }, load.signal);
        if (!load.signal.aborted) detail.value = value as Detail;
      } catch {
        if (!load.signal.aborted) error.value = "无法读取 Agent 详情。";
      }
    }

    onMounted(() => { void list.read(); });
    onUnmounted(() => { reading?.abort(); catalog?.abort(); });
    const command = useCommands(props.api, async () => {
      await Promise.all([list.read(), readDetail()]);
    });

    function select(agent_id: string) {
      selected.value = agent_id;
      detail.value = null;
      creating.value = false;
      void readDetail();
      readEndpoints();
    }

    function detailView(item: Detail) {
      const scope = { project_id: item.project_id, agent_id: item.agent_id };
      const editable = !props.archived && !item.archived;
      const core = item.core;
      const state = item.runtime;
      const busy = command.busy.value;
      return h("li", { key: item.agent_id + ":" + item.revision }, [
        h("h4", "Agent 详情"),
        h("p", [item.name, " · 模板修订 v" + item.template_revision]),
        h("p", { role: "status" }, phases[state.phase] ?? state.phase),
        state.error && notice(state.error),
        h("p", "当前工作目录 " + (item.workspace.current ?? "未绑定")),
        h("p", "下次启动工作目录 " + (item.workspace.next_start ?? "未配置")),
        item.workspace.problem && notice(item.workspace.problem.message),
        h("div", { class: "project-agent-actions" }, [
          editable && state.phase !== "ready" && state.phase !== "unavailable" && h("button", {
            type: "button", disabled: busy, onClick: () => command.run("project-agent-start", scope),
          }, "启动 Agent"),
          (state.phase === "ready" || state.instance_id) && h("button", {
            type: "button", disabled: busy, onClick: () => command.run("project-agent-stop", scope),
          }, "停止 Agent"),
          h("button", { type: "button", onClick: readDetail }, "刷新详情"),
          !props.archived && h("button", {
            type: "button", disabled: busy,
            onClick: () => command.run("project-agent-archive", {
              ...scope, expected_revision: item.revision, archived: !item.archived,
            }),
          }, item.archived ? "恢复 Agent" : "归档 Agent"),
        ]),
        editable && h("form", { onSubmit: (event: Event) => submit(event, (data) =>
          command.run("project-agent-update", {
            ...scope, expected_revision: item.revision, name: fieldValue(data, "displayName"),
            description: fieldValue(data, "description"),
          })) }, [
          field("展示名称", "displayName", item.name),
          field("说明", "description", item.description, true),
          h("button", { type: "submit", disabled: busy }, "保存展示"),
        ]),
        editable && core && h("form", {
          key: String(core.config_revision), onSubmit: (event: Event) => submit(event, (data) =>
            command.run("project-agent-configure", {
              ...scope, expected_revision: core.config_revision,
              model_endpoint: fieldValue(data, "modelEndpoint") || null,
              system_prompt: fieldValue(data, "prompt"),
            })),
        }, [
          h("label", ["模型端点", h("input", {
            name: "modelEndpoint", value: core.model_endpoint ?? "", list: listId,
          })]),
          h("datalist", { id: listId }, (names.value ?? []).map((name) => h("option", { value: name }))),
          core.model_endpoint && names.value && !names.value.includes(core.model_endpoint) &&
            h("p", "当前端点不在可选目录中。启动前请核对端点名称和运行时支持的接口格式。"),
          h("label", ["系统提示词", h("textarea", { name: "prompt", value: core.system_prompt })]),
          h("button", { type: "submit", disabled: busy }, "保存下次启动配置"),
        ]),
      ]);
    }

    return () => h("section", { class: "project-panel", "aria-label": "Agent 管理" }, [
      h("h3", "Agent 管理"),
      notice(list.error.value || command.error.value || error.value),
      !props.archived && h("button", { type: "button", disabled: command.busy.value,
        onClick: () => { creating.value = !creating.value; },
      }, creating.value ? "关闭创建表单" : "新建 Agent"),
      creating.value && h(AgentCreation, {
        host: props.host, busy: command.busy.value,
        create: (input) => command.run("project-agent-create", { project_id: props.projectId, ...input },
          (result) => select((result as ProjectAgent).agent_id), true),
      }),
      h("ul", { class: "project-records" }, [
        ...list.data.value.items.map((item) => h("li", { key: item.agent_id }, [
          h("button", { type: "button", "aria-pressed": selected.value === item.agent_id,
            onClick: () => select(item.agent_id),
          }, item.name),
          item.archived && h("span", "已归档"),
        ])),
        detail.value && detailView(detail.value),
      ]),
      !list.loading.value && !list.error.value && !list.data.value.items.length && h("p", "暂无 Agent"),
      more(list.data.value.next !== null, list.loading.value, () => list.read(true)),
    ]);
  },
});
