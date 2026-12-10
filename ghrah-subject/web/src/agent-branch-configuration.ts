import type { PropType } from "vue";
import { defineComponent, h, onMounted, onUnmounted, ref, shallowRef, useId, watch } from "vue";
import { branchConfiguration } from "./agent-manager-client.ts";
import type { BranchConfigurationSnapshot, SessionScope } from "./agent-manager-client.ts";
import type { ManagementApi } from "./api.ts";
import { fieldValue, notice, submit, useCommands } from "./controls.ts";

export const BranchConfigurationEditor = defineComponent({
  props: {
    api: { type: Object as PropType<ManagementApi>, required: true },
    scope: { type: Object as PropType<SessionScope>, required: true },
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
    const listId = useId();
    const headId = useId();
    let request: AbortController | undefined;
    const commands = useCommands(props.api, async () => {});
    onUnmounted(() => request?.abort());

    function show(value: unknown) {
      const snapshot = branchConfiguration(value, props.branchId);
      state.value = snapshot;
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
      if (state.value?.head_node_id !== head) void read();
    });

    return () => {
      const snapshot = state.value;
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
        notice(error.value || commands.error.value),
        reading.value && !snapshot && h("p", { role: "status" }, "正在读取分支配置…"),
        snapshot && h("form", {
          key: snapshot.head_node_id,
          class: "project-agent-config-form",
          "aria-describedby": headId,
          onSubmit: (event: Event) => submit(event, async (data) => {
            if (!props.editable || reading.value || error.value) return;
            await commands.run("project-agent-branch-configure", {
              ...props.scope, branch_id: props.branchId, expected_head: snapshot.head_node_id,
              configuration: {
                ...snapshot.configuration, model_endpoint: fieldValue(data, "endpoint") || null,
                system_prompt: fieldValue(data, "prompt"),
              },
            }, show, true);
          }),
        }, [
          h("label", ["分支模型端点", h("input", {
            name: "endpoint", readonly: !props.editable, maxlength: 256, list: listId,
            defaultValue: snapshot.configuration.model_endpoint ?? "",
          })]),
          h("datalist", { id: listId }, (props.modelNames ?? []).map((name) => h("option", { value: name }))),
          h("label", ["分支系统提示词", h("textarea", {
            name: "prompt", rows: 8, readonly: !props.editable, defaultValue: snapshot.configuration.system_prompt,
          })]),
          props.editable && h("button", {
            type: "submit", disabled: reading.value || commands.busy.value || !!error.value,
          }, "保存分支配置"),
        ]),
      ]);
    };
  },
});
