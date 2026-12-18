import type { PropType } from "vue";
import { defineComponent, h, onMounted, onUnmounted, ref, shallowRef, useId, watch } from "vue";
import { branchConfiguration } from "./agent-manager-client.ts";
import type { BranchConfigurationSnapshot, BranchRoomScope, BranchTool, BranchToolMode } from "./agent-manager-client.ts";
import type { ManagementApi } from "./api.ts";
import { ModelOptionFields, readModelOptions } from "./agent-model-options.ts";
import { fieldValue, notice, submit, useCommands } from "./controls.ts";

function toolKey(ref: BranchTool["ref"], name: string) {
  return JSON.stringify([ref.package, ref.version, ref.member, name]);
}

function toolRows(snapshot: BranchConfigurationSnapshot) {
  const saved = new Map(snapshot.tools.map((tool) => [toolKey(tool.ref, tool.name), tool]));
  return snapshot.tool_candidates.flatMap(({ ref, aliases, binding_ids, executor_registered }) =>
    (aliases.length ? aliases : [ref.member]).map((name) => {
      const key = toolKey(ref, name);
      return {
        key, ref, name, bindingId: binding_ids[name], registered: executor_registered, saved: saved.get(key),
        label: name === ref.member ? name : `${ref.member} · ${name}`,
      };
    }));
}

function enabled(tool?: BranchTool) {
  return !!tool && tool.reason !== "TOOL_NOT_SELECTED" && tool.reason !== "ABILITY_NOT_SELECTED" && tool.reason !== "TEXT_ONLY_POLICY";
}

const reasons: Readonly<Record<string, string>> = {
  BINDING_UNAVAILABLE: "绑定或授权已失效",
  BINDING_MISMATCH: "绑定指向了其他成员",
  TOOL_NOT_MANAGED: "当前未发布为受管工具",
  INVALID_TOOL_NAME: "工具名不适用于模型",
  TEXT_ONLY_POLICY: "纯文本分支已关闭工具声明",
  SYSTEM_NAME_RESERVED: "工具名由 Core 保留",
};

function toolStatus(tool: BranchTool | undefined, registered: boolean): string {
  if (tool?.declared) return registered ? "已启用，执行端口已登记" : "已启用，执行端口不可用";
  if (tool && enabled(tool)) return reasons[tool.reason ?? ""] ?? "当前不可声明";
  return registered ? "未启用，执行端口已登记" : "未启用，执行端口不可用";
}

export const BranchConfigurationEditor = defineComponent({
  props: {
    api: { type: Object as PropType<ManagementApi>, required: true },
    scope: { type: Object as PropType<BranchRoomScope>, required: true },
    branchId: { type: String, required: true },
    expectedHead: { type: String, required: true },
    modelNames: { type: Array as PropType<string[] | null>, default: null },
    editable: Boolean,
  },
  emits: { observed: (_head: string) => true },
  setup(props, { emit }) {
    const state = shallowRef<BranchConfigurationSnapshot | null>(null);
    const reading = ref(false);
    const error = ref("");
    const dirty = ref(false);
    const toolsDirty = ref(false);
    const mode = ref<BranchToolMode>("inherit");
    const revision = ref(0);
    const listId = useId();
    const headId = useId();
    let request: AbortController | undefined;
    const commands = useCommands(props.api, read);
    onUnmounted(() => request?.abort());

    function show(value: unknown) {
      const snapshot = branchConfiguration(value, props.branchId);
      state.value = snapshot;
      mode.value = snapshot.configuration.tool_mode;
      dirty.value = false;
      toolsDirty.value = false;
      revision.value += 1;
      emit("observed", snapshot.head_node_id);
    }

    async function read() {
      request?.abort();
      const current = new AbortController();
      request = current;
      reading.value = true;
      error.value = "";
      try {
        const value = await props.api.call(
          "project-agent-branch-configuration", { ...props.scope, branch_id: props.branchId }, current.signal,
        );
        if (!current.signal.aborted) show(value);
      } catch {
        if (!current.signal.aborted) error.value = "无法读取分支配置。";
      } finally {
        if (!current.signal.aborted) reading.value = false;
      }
    }
    onMounted(read);
    watch(() => props.expectedHead, (head) => {
      if (!dirty.value && !commands.busy.value && state.value?.head_node_id !== head) void read();
    });

    return () => {
      const snapshot = state.value;
      const tools = snapshot ? toolRows(snapshot) : [];
      const keys = new Set(tools.map((tool) => tool.key));
      const unavailable = snapshot?.tools.filter((tool) =>
        enabled(tool) && !keys.has(toolKey(tool.ref, tool.name))) ?? [];
      const editable = props.editable && !!snapshot?.tool_selection_editable;
      return h("section", { class: "project-agent-stack", "aria-label": "分支配置", "aria-busy": reading.value }, [
        h("div", { class: "project-agent-actions" }, [
          snapshot && h("p", { id: headId, class: "project-agent-identity" }, ["Branch Head ", h("code", snapshot.head_node_id)]),
          h("button", {
            type: "button", disabled: reading.value || commands.busy.value,
            onClick: () => {
              commands.error.value = "";
              void read();
            },
          }, "刷新分支配置"),
        ]),
        snapshot?.pendingRevision && h("p", { role: "status" }, "正在编辑待采用的配置。当前迭代继续使用原配置。"),
        notice(error.value || commands.error.value),
        reading.value && !snapshot && h("p", { role: "status" }, "正在读取分支配置…"),
        snapshot && h("form", {
          key: revision.value,
          onInput: () => { dirty.value = true; },
          class: "project-agent-config-form",
          "aria-describedby": headId,
          onSubmit: (event: Event) => submit(event, async (data) => {
            if (!props.editable || reading.value || error.value) return;
            const selection = tools.flatMap((tool, index) => {
              if (!data.has(`enabled-${index}`)) return [];
              const name = fieldValue(data, `alias-${index}`).trim() || tool.name;
              return [{
                ref: tool.ref, name,
                ...(name === tool.name && tool.bindingId ? { binding_id: tool.bindingId } : {}),
              }];
            });
            await commands.run("project-agent-branch-configure", {
              ...props.scope, branch_id: props.branchId, expected_head: snapshot.head_node_id,
              ...(snapshot.pendingRevision ? { expected_revision: snapshot.pendingRevision } : {}),
              configuration: {
                ...snapshot.configuration, model_endpoint: fieldValue(data, "endpoint") || null,
                communication_timeout: Number(fieldValue(data, "communication_timeout")),
                model_options: readModelOptions(data),
                tool_mode: editable ? mode.value : snapshot.configuration.tool_mode,
                bindings: editable && mode.value !== "override" ? [] : snapshot.configuration.bindings,
                system_prompt: fieldValue(data, "prompt"),
              },
              ...(editable && toolsDirty.value && mode.value === "override" ? { tool_selection: selection } : {}),
            }, () => { dirty.value = false; }, true);
          }),
        }, [
          h("label", ["分支模型端点", h("input", {
            name: "endpoint", readonly: !props.editable, maxlength: 256, list: listId,
            defaultValue: snapshot.configuration.model_endpoint ?? "",
          })]),
          h("datalist", { id: listId }, (props.modelNames ?? []).map((name) => h("option", { value: name }))),
          h("label", ["模型步骤超时（秒，-1 为不限时）", h("input", {
            name: "communication_timeout", type: "number", min: -1, step: "any", required: true,
            readonly: !props.editable, defaultValue: snapshot.configuration.communication_timeout,
          })]),
          h(ModelOptionFields, {
            endpointList: listId,
            options: snapshot.configuration.model_options, profile: snapshot.endpointProfile,
            editable: props.editable, source: snapshot.source,
          }),
          h("label", ["分支系统提示词", h("textarea", {
            name: "prompt", rows: 8, readonly: !props.editable, defaultValue: snapshot.configuration.system_prompt,
          })]),
          h("div", { class: "agent-branch-policy" }, [
            h("label", ["分支工具策略", h("select", {
              value: mode.value, disabled: !editable || reading.value || commands.busy.value,
              onChange: (event: Event) => {
                const selected = (event.currentTarget as HTMLSelectElement).value as BranchToolMode;
                mode.value = selected;
                dirty.value = true;
                toolsDirty.value = true;
              },
            }, [
              h("option", { value: "inherit" }, "继承 Agent 成员的默认工具"),
              h("option", { value: "override" }, "仅本分支显式覆盖"),
              h("option", { value: "text_only" }, "纯文本（不声明工具）"),
            ])]),
            h("p", { class: "agent-branch-policy-note" }, mode.value === "override"
              ? "覆盖只影响这个分支，由 Core 按下方选择声明工具；Agent 的成员授权和调用名统一在「能力管理」中维护。"
              : mode.value === "text_only"
                ? "纯文本分支不向模型声明任何工具，也不会调整 Agent 的成员授权。"
                : "默认从 Agent 成员池读取已授权工具及其调用名，无需在这里重复配置；可返回「能力管理」调整授权。"),
          ]),
          snapshot.endpointLimited && h("p", "最近一次领取时，模型端点不支持工具调用。"),
          snapshot.lastClaim && h("p", [
            snapshot.lastClaim.exclusive ? "上次领取为独占轮次，声明工具 " : "上次领取为共享轮次，声明工具 ",
            snapshot.lastClaim.declarations.join("、") || "无",
          ]),
          mode.value === "override" && h("fieldset", {
            class: "project-agent-branch-tools",
            disabled: !editable || reading.value || commands.busy.value,
            onInput: () => { toolsDirty.value = true; },
          }, [
            h("legend", "仅本分支覆盖工具"),
            h("p", { class: "agent-branch-tools-hint" }, "以下是 Agent 成员池中可用于覆盖的已授权工具。勾选决定当前分支是否声明，工具名仅在本分支生效。"),
            !tools.length && h("p", "暂无已授权且可声明的工具。"),
            tools.length > 0 && h("ul", tools.map((tool, index) => h("li", { key: tool.key }, [
              h("label", { class: "project-agent-tool-choice" }, [
                h("input", {
                  type: "checkbox", name: `enabled-${index}`,
                  defaultChecked: enabled(tool.saved) && tool.saved?.reason !== "BINDING_MISMATCH",
                }),
                h("span", tool.label),
                h("small", `${tool.ref.package} · ${tool.ref.version}`),
              ]),
              h("label", { class: "project-agent-tool-alias" }, [
                "工具名",
                h("input", {
                  name: `alias-${index}`, "aria-label": `工具名 ${tool.label}`, maxlength: 64,
                  defaultValue: tool.name === tool.ref.member ? "" : tool.name, placeholder: tool.name,
                }),
              ]),
              h("small", toolStatus(tool.saved, tool.registered)),
            ]))),
            unavailable.length > 0 && h("ul", { "aria-label": "当前不可选的分支工具" }, unavailable.map((tool) =>
              h("li", { key: toolKey(tool.ref, tool.name) }, [
                h("span", `${tool.name} · ${tool.ref.package} · ${tool.ref.version} · ${tool.ref.member}`),
                h("small", toolStatus(tool, tool.executor_registered)),
              ]))),
          ]),
          props.editable && h("button", {
            type: "submit", disabled: reading.value || commands.busy.value || !!error.value,
          }, "保存分支配置"),
        ]),
      ]);
    };
  },
});
