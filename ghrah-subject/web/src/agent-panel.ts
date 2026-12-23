import type { ObserverHost } from "@ghrah/observer-web/host";
import type { PropType } from "vue";
import { defineComponent, h, nextTick, onMounted, onUnmounted, ref, shallowRef, useId } from "vue";
import { AgentCreation } from "./agent-creation.ts";
import { AgentAbilities } from "./agent-abilities.ts";
import { agentCard, agentFilters, agentPhaseLabel } from "./agent-directory.ts";
import { AgentBranches } from "./agent-branches.ts";
import type { AgentBranchSections } from "./agent-branches.ts";
import { AgentUsage } from "./agent-usage.ts";
import { AgentWorkspace } from "./agent-workspace.ts";
import { ModelOptionFields, readModelOptions } from "./agent-model-options.ts";
import { createdAgent } from "./api.ts";
import type { AgentFilters, AgentRuntimeSummary, AgentWorkspaceStatus, ManagementApi, ProjectAgent } from "./api.ts";
import { fieldValue, more, notice, submit, useCommands, usePage } from "./controls.ts";
import { TurnControls, turnControlErrors } from "./room/turn-controls.ts";
import { isTurnControlTarget, turnStateLabels } from "./room/turn-data.ts";
import { templatesApi } from "./template-client.ts";

interface ExecutionPolicy {
  configured_slots: number | null;
  effective_slots: number;
  default_slots: number;
  max_slots: number;
  revision: number;
}

interface Detail extends ProjectAgent {
  core: {
    config_revision: number;
    model_endpoint: string | null;
    model_options?: Record<string, unknown>;
    endpoint_profile?: Record<string, unknown> | null;
    system_prompt: string;
    execution_policy?: ExecutionPolicy;
  } | null;
  runtime: AgentRuntimeSummary & {
    instance_id?: string | null;
    error?: string | null;
    busy: boolean | null;
    executing_branch_id?: string | null;
    occupied_slots?: number | null;
    turn_slots?: number | null;
    wait_reason?: string | null;
    active_turns?: unknown[];
    suspended_turns?: unknown[];
    details?: { config_revision?: number };
  };
  workspace: AgentWorkspaceStatus;
}

const STATUS_INTERVAL = 2000;
const WAIT_REASONS: Readonly<Record<string, string>> = {
  agent_offline: "Agent 尚未运行",
  branch_head: "等待分支队首",
  slot_limit: "已达执行槽位上限",
  exclusive_running: "等待独占轮次结束",
  exclusive_wait: "独占轮次正在等待其他槽收尾",
  compaction: "正在独占压缩上下文",
};

const AgentDefaultConfiguration = defineComponent({
  props: {
    item: { type: Object as PropType<Detail>, required: true },
    busy: { type: Boolean, required: true },
    editable: Boolean,
    modelNames: { type: Array as PropType<string[] | null>, default: null },
    run: { type: Function as PropType<ReturnType<typeof useCommands>["run"]>, required: true },
  },
  setup(props) {
    const listId = "agent-model-options-" + useId();
    return () => {
      const { item, busy, modelNames } = props;
      const scope = { project_id: item.project_id, agent_id: item.agent_id };
      const core = item.core;
      return core && h("form", {
          class: "project-agent-config-form",
          key: "core:" + core.config_revision, onSubmit: (event: Event) => submit(event, async (data) => {
            if (!props.editable) return;
            await props.run("project-agent-configure", {
              ...scope, expected_revision: core.config_revision,
              model_endpoint: fieldValue(data, "modelEndpoint") || null,
              model_options: readModelOptions(data),
              system_prompt: fieldValue(data, "prompt"),
            });
          }),
        }, [
          h("label", ["模型端点", h("input", {
            name: "modelEndpoint", defaultValue: core.model_endpoint ?? "", list: listId, readonly: !props.editable,
          })]),
          h("datalist", { id: listId }, (modelNames ?? []).map((name) => h("option", { value: name }))),
          core.model_endpoint && modelNames && !modelNames.includes(core.model_endpoint) &&
            h("p", "当前端点不在可选目录中。请核对端点名称与接口格式。"),
          h(ModelOptionFields, {
            endpointList: listId,
            options: core.model_options, profile: core.endpoint_profile, editable: props.editable,
            source: "新建空白分支时采用这些默认值。",
          }),
          h("label", ["系统提示词", h("textarea", {
            "aria-label": "系统提示词",
            name: "prompt", rows: 8, defaultValue: core.system_prompt, readonly: !props.editable,
          })]),
          props.editable && h("button", { type: "submit", disabled: busy }, "保存新分支默认配置"),
      ]);
    };
  },
});

export const AgentPanel = defineComponent({
  props: {
    host: { type: Object as PropType<ObserverHost>, required: true },
    api: { type: Object as PropType<ManagementApi>, required: true },
    projectId: { type: String, required: true },
    projectName: String,
    archived: { type: Boolean, required: true },
    deleteEnabled: Boolean,
    usageEnabled: Boolean,
    branchReadEnabled: Boolean,
    actionChainEnabled: Boolean,
    contextWriteEnabled: Boolean,
    branchForkEnabled: Boolean,
    roomDefaultBranchWrite: Boolean,
    branchUpdateEnabled: Boolean,
    branchConfigurationEnabled: Boolean,
    branchCompactionEnabled: Boolean,
    branchCompactionEditable: Boolean,
    turnControlEnabled: Boolean,
    executionWriteEnabled: Boolean,
    abilityAccess: { type: String as PropType<"read" | "write"> },
    workspaceAccess: { type: String as PropType<"read" | "write"> },
  },
  setup(props) {
    const panelId = useId();
    const detailId = `${panelId}-agent-detail`;
    const searchId = `${panelId}-agent-search`;
    const cardId = (agentId: string) => `${panelId}-agent-card-${agentId}`;
    const filters = shallowRef<AgentFilters>({ query: "", phase: null, archive_state: "active" });
    const list = usePage((cursor, signal) => props.api.agents(props.projectId, cursor, signal, filters.value));
    const detail = shallowRef<Detail | null>(null);
    const live = shallowRef<Detail | null>(null);
    const selected = ref<string | null>(null);
    const error = ref("");
    const creating = ref(false);
    const names = shallowRef<string[] | null>(null);
    const detailVersion = ref(0);
    let reading: AbortController | undefined;
    let catalog: AbortController | undefined;
    let timer: number | undefined;

    function updateFilters(next: AgentFilters) {
      const previous = filters.value;
      if (next.query === previous.query && next.phase === previous.phase &&
          next.archive_state === previous.archive_state) return;
      filters.value = next;
      list.data.value = { items: [], next: null, revision: null };
      void list.read();
    }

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

    async function readDetail(statusOnly = false) {
      if (statusOnly && reading) return;
      reading?.abort();
      if (!selected.value) return;
      const load = new AbortController();
      reading = load;
      try {
        const value = await props.api.call("project-agent-get", {
          project_id: props.projectId, agent_id: selected.value,
        }, load.signal);
        if (load.signal.aborted) return;
        const next = value as Detail;
        if (next.agent_id !== selected.value || next.project_id !== props.projectId) {
          throw new TypeError("详情与选中身份不符");
        }
        const previous = live.value;
        live.value = next;
        if (next.deletion_state === "deleted") {
          closeDetail();
          void list.read();
          return;
        }
        if (!statusOnly || !detail.value) detail.value = next;
        const page = list.data.value;
        const row = page.items.find((item) => item.agent_id === next.agent_id);
        const changedSummary = previous && (previous.name !== next.name ||
          previous.description !== next.description || previous.archived !== next.archived);
        const changedFilterMatch = previous && filters.value.phase &&
          previous.runtime.phase !== next.runtime.phase;
        if (statusOnly && (changedSummary || changedFilterMatch)) {
          void list.read();
        } else if (statusOnly && row && row.runtime?.phase !== next.runtime.phase) {
          list.data.value = {
            ...page,
            items: page.items.map((item) => item === row
              ? { ...item, runtime: { phase: next.runtime.phase } }
              : item),
          };
        }
        error.value = "";
      } catch {
        if (!load.signal.aborted) error.value = "无法读取 Agent 详情。";
      } finally {
        if (reading === load) reading = undefined;
      }
    }

    const command = useCommands(props.api, async () => {
      await Promise.all([list.read(), readDetail()]);
      return !list.error.value && !error.value;
    });

    function refreshVisible() {
      if (!document.hidden && !command.busy.value) void readDetail(true);
    }

    onMounted(() => {
      void list.read();
      timer = window.setInterval(refreshVisible, STATUS_INTERVAL);
      document.addEventListener("visibilitychange", refreshVisible);
    });
    onUnmounted(() => {
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", refreshVisible);
      reading?.abort();
      catalog?.abort();
    });

    function select(agent_id: string, load = true) {
      selected.value = agent_id;
      detail.value = null;
      live.value = null;
      error.value = "";
      creating.value = false;
      if (load) void readDetail();
      readEndpoints();
      void nextTick(() => {
        if (selected.value === agent_id) document.getElementById(detailId)?.focus();
      });
    }

    function closeDetail() {
      const previous = selected.value;
      selected.value = null;
      reading?.abort();
      catalog?.abort();
      detail.value = null;
      live.value = null;
      error.value = "";
      void nextTick(() => {
        if (selected.value !== null || !previous) return;
        (document.getElementById(cardId(previous)) ?? document.getElementById(searchId))?.focus();
      });
    }

    async function changeLifecycle(action: "start" | "stop", item: ProjectAgent) {
      await command.run(`project-agent-${action}`, {
        project_id: item.project_id, agent_id: item.agent_id,
      });
      if (command.error.value) await readDetail();
    }

    function refreshDetail() {
      detailVersion.value += 1;
      void readDetail();
    }

    function detailView(item: Detail, current: Detail) {
      const scope = { project_id: item.project_id, agent_id: item.agent_id };
      const editable = !props.archived && !current.archived && !current.deletion_state;
      const state = current.runtime;
      const policy = current.core?.execution_policy;
      const formPolicy = item.core?.execution_policy;
      const busy = command.busy.value;
      const configRevision = state.phase === "ready" ? state.details?.config_revision : undefined;
      const turns = [...(state.active_turns ?? []), ...(state.suspended_turns ?? [])].filter(isTurnControlTarget);
      function sections({ configuration, chain, create, usesBranch }: Partial<AgentBranchSections> = {}) {
        return [
          h("section", { class: "project-agent-block", "aria-label": "Agent 概览" }, [
            h("h4", current.name),
            h("code", { class: "project-agent-identity" }, current.agent_id),
            h("p", { class: "ac-muted" }, [
              props.projectName && "项目 " + props.projectName + " · ",
              item.template_id && "模板 " + item.template_id + " · ",
              "模板修订 v" + item.template_revision,
            ]),
            !editable && current.description && h("p", current.description),
            h("div", { class: "project-agent-status" }, [
              h("span", { role: "status", class: "project-status-chip" }, agentPhaseLabel(state.phase)),
              h("span", { class: "project-status-chip" }, "期望状态 · " + (
                state.desired_state === "running" ? "保持运行" :
                state.desired_state === "stopped" ? "保持停止" : "暂不可用"
              )),
              state.phase === "ready" && h("span", { role: "status", class: "project-status-chip" },
                state.busy === true ? "处理中" : state.busy === false ? "空闲" : "忙碌状态暂不可用"),
              state.phase === "ready" && state.occupied_slots != null && state.turn_slots != null &&
                h("span", { class: "project-status-chip" }, "执行槽 " + state.occupied_slots + " / " + state.turn_slots),
              current.archived && h("span", { class: "project-status-chip" }, "已归档"),
            ]),
            state.error && notice(state.error),
            state.recovery === "pause" && h("p", "本次重启已暂停恢复，等待手动启动。"),
            state.recovery === "drop" && h("p", "按项目设置跳过了本次重启恢复。"),
            current.core === null && h("p", "Core 配置暂不可用。"),
            current.core && configRevision !== undefined && configRevision !== current.core.config_revision &&
              h("p", "已保存的新配置用于之后创建的分支。"),
            h("div", { class: "project-agent-actions" }, [
              editable && (state.phase === "disabled" || state.phase === "failed") && h("button", {
                type: "button", disabled: busy || !!error.value, onClick: () => changeLifecycle("start", item),
              }, "启动 Agent"),
              (state.desired_state === "running" || state.phase === "ready" || state.instance_id) && h("button", {
                type: "button", disabled: busy || !!error.value, onClick: () => changeLifecycle("stop", item),
              }, "停止 Agent"),
              create,
              h("button", { type: "button", onClick: refreshDetail }, "刷新详情"),
              !props.archived && !current.deletion_state && h("button", {
                type: "button", disabled: busy,
                onClick: () => command.run("project-agent-archive", {
                  ...scope, expected_revision: current.revision, archived: !current.archived,
                }),
              }, current.archived ? "恢复 Agent" : "归档 Agent"),
              props.deleteEnabled && !props.archived && h("button", {
                type: "button", disabled: busy || state.busy === true,
                onClick: () => {
                  if (current.deletion_state !== "deleting" &&
                      !window.confirm(`永久删除「${item.name}」？会停止 Agent 并移除其授权及 Room 成员关系。历史消息会保留。`)) return;
                  void command.run("project-agent-delete", {
                    ...scope, expected_revision: current.revision, confirm: true,
                  }, closeDetail);
                },
              }, current.deletion_state === "deleting" ? "继续删除 Agent" : "永久删除 Agent"),
            ]),
            props.actionChainEnabled && chain,
            editable && h("form", {
              key: item.revision, onSubmit: (event: Event) => submit(event, (data) =>
                command.run("project-agent-update", {
                  ...scope, expected_revision: item.revision, name: fieldValue(data, "displayName"),
                  description: fieldValue(data, "description"),
                })),
            }, [
              h("label", ["展示名称", h("input", { name: "displayName", required: true, defaultValue: item.name })]),
              h("label", ["说明", h("input", { name: "description", defaultValue: item.description })]),
              h("button", { type: "submit", disabled: busy }, "保存展示"),
            ]),
            h("div", { class: "project-agent-subsection" }, [
              h("h5", "模型与系统提示词"),
              h("details", { open: !usesBranch, class: "project-agent-stack" }, [
                h("summary", "Agent 模型默认值"),
                h(AgentDefaultConfiguration, { item, busy, editable, modelNames: names.value, run: command.run }),
              ]),
              configuration,
            ]),
            policy && h("section", { class: "project-agent-subsection", "aria-label": "Agent 并发配置" }, [
              h("h5", "并发配置"),
              h("p", [
                policy.configured_slots === null ? "继承发行版" : "Agent 已配置 " + policy.configured_slots,
                " · 有效上限 " + policy.effective_slots + " · 发行版默认 " + policy.default_slots +
                  " · 发行版上限 " + policy.max_slots,
              ]),
              policy.configured_slots !== null && policy.configured_slots > policy.max_slots &&
                h("p", "当前发行版限制了已保存的并发上限。"),
              state.wait_reason && WAIT_REASONS[state.wait_reason] &&
                h("p", { role: "status" }, WAIT_REASONS[state.wait_reason]),
              editable && props.executionWriteEnabled && formPolicy && h("form", {
                key: formPolicy.revision,
                onSubmit: (event: Event) => submit(event, (data) => {
                  const value = fieldValue(data, "configuredSlots");
                  return command.run("project-agent-execution-configure", {
                    ...scope, configured_slots: value === "" ? null : Number(value),
                    expected_revision: formPolicy.revision,
                  });
                }),
              }, [
                h("label", ["并发槽位上限", h("input", {
                  name: "configuredSlots", type: "number", min: 1, max: policy.max_slots, step: 1,
                  defaultValue: formPolicy.configured_slots ?? "", placeholder: "留空继承发行版",
                })]),
                h("button", { type: "submit", disabled: busy || !!error.value }, "保存并发配置"),
              ]),
            ]),
            !props.actionChainEnabled && turns.length > 0 && h("ul", { "aria-label": "活动与挂起轮次" }, turns.map((turn) => h("li", {
              key: turn.turn_id,
            }, [
              h("p", [
                turnStateLabels[turn.state], " · 分支 ", h("code", turn.branch_id),
                turn.error && " · " + (turnControlErrors[turn.error] ?? turn.error),
              ]),
              props.turnControlEnabled && !error.value && h(TurnControls, {
                api: props.api, projectId: props.projectId, target: turn, surface: "management",
                abortOnly: !editable,
                refresh: () => readDetail(true),
              }),
            ]))),
          ]),
          props.abilityAccess && h(AgentAbilities, {
            key: item.agent_id, api: props.api, scope,
            editable: editable && props.abilityAccess === "write",
          }),
          !props.actionChainEnabled && chain,
          props.usageEnabled && h(AgentUsage, {
            key: item.agent_id, api: props.api, projectId: item.project_id, agentId: item.agent_id,
          }),
          props.workspaceAccess ? h(AgentWorkspace, {
            key: item.agent_id, api: props.api, projectId: item.project_id, agentId: item.agent_id,
            runtime: current.workspace, editable: editable && props.workspaceAccess === "write",
            refreshAgent: () => readDetail(true),
          }) : h("section", { class: "project-agent-block", "aria-label": "工作目录" }, [
            h("h4", "工作目录"),
            h("p", `当前绑定目录 ${current.workspace.current ?? "未绑定"}`),
            h("p", `首次工具调用可绑定的目录 ${current.workspace.next_start ?? "未配置"}`),
            current.workspace.problem && notice(current.workspace.problem.message),
          ]),
        ];
      }
      if (!props.branchReadEnabled) return sections();
      return h(AgentBranches, {
        key: item.agent_id, host: props.host, api: props.api, projectId: item.project_id, agentId: item.agent_id,
        executingBranchId: state.executing_branch_id,
        executionKnown: !error.value && (state.busy === false || !!state.executing_branch_id),
        actionChainEnabled: props.actionChainEnabled,
        contextEditable: editable && props.contextWriteEnabled,
        forkEditable: editable && props.branchForkEnabled,
        roomDefaultBranchEditable: editable && props.roomDefaultBranchWrite,
        branchUpdateEnabled: editable && props.branchUpdateEnabled,
        branchConfigurationEnabled: props.branchConfigurationEnabled,
        branchConfigurationEditable: editable,
        branchCompactionEnabled: props.branchCompactionEnabled,
        branchCompactionEditable: editable && props.branchCompactionEditable,
        modelNames: names.value,
        refreshVersion: detailVersion.value,
        turns, controlEnabled: props.turnControlEnabled && !error.value,
        abortOnly: !editable, refreshAgent: () => readDetail(true),

      }, { default: sections });
    }

    return () => h("section", { class: "project-panel project-agent-panel", "aria-label": "Agent 管理" }, [
      h("header", { class: "project-agent-panel-head" }, [
        h("h3", "Agent 管理"),
        !props.archived && h("button", { type: "button", disabled: command.busy.value,
          "aria-expanded": creating.value, onClick: () => { creating.value = !creating.value; },
        }, creating.value ? "关闭创建表单" : "新建 Agent"),
      ]),
      notice(command.error.value),
      command.retryCreation.value && h("div", { class: "agent-builder-actions" }, [
        h("button", {
          type: "button", disabled: command.busy.value,
          onClick: () => command.retryCreation.value?.(),
        }, "按原请求重试"),
        h("button", {
          type: "button", disabled: command.busy.value, onClick: () => list.read(),
        }, "核对项目目录"),
      ]),
      creating.value && h(AgentCreation, {
        host: props.host, busy: command.busy.value,
        create: (input) => {
          const request = { ...input, project_id: props.projectId };
          return command.run("project-agent-create", request, (result) => {
            const item = createdAgent(result, request);
            if (item.project_id !== props.projectId) return;
            if (item.deletion_state) {
              creating.value = false;
              command.error.value = "原请求对应的 Agent 已进入删除流程。";
              return;
            }
            select(item.agent_id, false);
          }, true);
        },
        cancel: () => { creating.value = false; },
      }),
      h("div", { class: ["project-agent-layout", { "is-detail-open": selected.value !== null }] }, [
        h("div", { class: "project-agent-directory" }, [
          agentFilters(searchId, filters.value, updateFilters),
          notice(list.error.value),
          list.error.value && h("button", { type: "button", onClick: () => list.read() }, "重新读取目录"),
          h("ul", { class: "project-agent-cards", "aria-label": "项目 Agent", "aria-busy": list.loading.value },
            list.data.value.items.map((item) => agentCard(
              item, cardId(item.agent_id), detailId, selected.value === item.agent_id,
              () => selected.value === item.agent_id ? closeDetail() : select(item.agent_id),
            ))),
          !list.loading.value && !list.error.value && !list.data.value.items.length && h("p", {
            class: "project-agent-empty",
          }, list.data.value.next !== null ? "当前批次没有匹配结果，可继续加载。" : "暂无符合条件的 Agent"),
          more(list.data.value.next !== null, list.loading.value, () => list.read(true)),
        ]),
        selected.value && h("section", {
          id: detailId, class: "project-agent-detail", "aria-label": "Agent 详情", tabindex: -1,
        }, [
          h("div", { class: "project-agent-detail-head" }, [
            h("button", { type: "button", onClick: closeDetail }, "返回 Agent 目录"),
          ]),
          notice(error.value),
          detail.value && live.value ? detailView(detail.value, live.value) : error.value
            ? h("button", { type: "button", onClick: () => readDetail() }, "重新读取详情")
            : h("p", { role: "status" }, "正在读取 Agent 详情…"),
        ]),
      ]),
    ]);
  },
});
