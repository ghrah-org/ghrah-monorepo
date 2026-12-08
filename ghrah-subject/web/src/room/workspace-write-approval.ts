import { defineComponent, h, ref } from "vue";
import type { PropType } from "vue";
import type { WorkspaceWriteInput, WriteApproval } from "./human-input-data.ts";

export const WorkspaceWriteApproval = defineComponent({
  props: {
    request: { type: Object as PropType<WorkspaceWriteInput>, required: true },
    canRespond: Boolean,
    respond: { type: Function as PropType<(approval: WriteApproval) => Promise<void>>, required: true },
  },
  setup(props) {
    const busy = ref(false);
    const done = ref(false);
    const error = ref("");

    async function submit(approve: boolean) {
      if (!props.canRespond || busy.value || done.value) return;
      busy.value = true;
      error.value = "";
      try {
        await props.respond({ approve });
        done.value = true;
      } catch (failure) {
        const code = failure instanceof Error && "code" in failure ? failure.code : null;
        error.value = code === "IDEMPOTENCY_CONFLICT" ? "此写入已有审批结果。"
          : code === "ROOM_READ_ONLY" || code === "ACCESS_DENIED" ? "当前无法审批此写入。"
          : "暂时无法提交审批，请重试。";
      } finally {
        busy.value = false;
      }
    }

    return () => h("section", { class: "room-human-input", "aria-label": "审批 Workspace 文件写入" }, [
      h("p", [props.request.overwrite ? "覆盖文件 " : "创建文件 ", h("code", props.request.file_path)]),
      h("p", `写入 ${props.request.bytes} 字节`),
      props.request.preview && h("pre", props.request.preview),
      props.request.truncated && h("p", "仅显示开头 240 个字符"),
      props.canRespond && h("div", { class: "project-agent-actions" }, [
        h("button", { type: "button", disabled: busy.value || done.value, onClick: () => void submit(true) },
          "批准写入"),
        h("button", { type: "button", disabled: busy.value || done.value, onClick: () => void submit(false) },
          "拒绝写入"),
      ]),
      error.value && h("p", { role: "alert" }, error.value),
    ]);
  },
});
