import type { PropType } from "vue";
import { defineComponent, h, onMounted, onUnmounted, ref, shallowRef } from "vue";
import { branchConfiguration } from "./agent-manager-client.ts";
import type { BranchConfigurationSnapshot, SessionScope } from "./agent-manager-client.ts";
import type { ManagementApi } from "./api.ts";
import { fieldValue, notice, submit, useCommands } from "./controls.ts";

export const BranchConfigurationEditor = defineComponent({
  props: {
    api: { type: Object as PropType<ManagementApi>, required: true },
    scope: { type: Object as PropType<SessionScope>, required: true },
    branchId: { type: String, required: true },
    editable: Boolean,
  },
  emits: { saved: () => true },
  setup(props, { emit }) {
    const state = shallowRef<BranchConfigurationSnapshot | null>(null);
    const reading = ref(false);
    const error = ref("");
    const lifetime = new AbortController();
    const commands = useCommands(props.api, async () => { emit("saved"); });
    onUnmounted(() => lifetime.abort());

    async function read() {
      if (reading.value) return;
      reading.value = true;
      error.value = "";
      try {
        const value = await props.api.call(
          "project-agent-branch-configuration", { ...props.scope, branch_id: props.branchId }, lifetime.signal,
        );
        if (!lifetime.signal.aborted) state.value = branchConfiguration(value, props.branchId);
      } catch {
        if (!lifetime.signal.aborted) error.value = "无法读取分支配置。";
      } finally {
        reading.value = false;
      }
    }
    onMounted(read);

    return () => {
      const snapshot = state.value;
      return h("section", { "aria-label": "分支配置", "aria-busy": reading.value }, [
        h("h5", "分支配置"),
        notice(error.value || commands.error.value),
        h("button", { type: "button", disabled: reading.value || commands.busy.value, onClick: read }, "刷新分支配置"),
        snapshot && h("form", {
          key: snapshot.head_node_id,
          onSubmit: (event: Event) => submit(event, (data) => commands.run("project-agent-branch-configure", {
            ...props.scope, branch_id: props.branchId, expected_head: snapshot.head_node_id,
            configuration: {
              ...snapshot.configuration, model_endpoint: fieldValue(data, "endpoint") || null,
              system_prompt: fieldValue(data, "prompt"),
            },
          }, (value) => { state.value = branchConfiguration(value, props.branchId); }, true)),
        }, [
          h("label", ["分支模型端点", h("input", {
            name: "endpoint", readonly: !props.editable, maxlength: 256,
            value: snapshot.configuration.model_endpoint ?? "",
          })]),
          h("label", ["分支系统提示词", h("textarea", {
            name: "prompt", readonly: !props.editable, value: snapshot.configuration.system_prompt,
          })]),
          props.editable && h("button", {
            type: "submit", disabled: reading.value || commands.busy.value,
          }, "保存分支配置"),
        ]),
        snapshot && h("p", "提示词用于该分支后续轮次。模型调用目前使用受管实例的启动端点。"),
      ]);
    };
  },
});
