import { defineComponent, h, ref } from "vue";
import type { PropType } from "vue";
import type { ApprovalAnswer, ApprovalInput } from "./human-input-data.ts";

export const WorkspaceApproval = defineComponent({
  props: {
    request: { type: Object as PropType<ApprovalInput>, required: true },
    canRespond: Boolean,
    respond: { type: Function as PropType<(approval: ApprovalAnswer) => Promise<void>>, required: true },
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
        error.value = code === "IDEMPOTENCY_CONFLICT" ? "此调用已有审批结果。"
          : code === "ROOM_READ_ONLY" || code === "ACCESS_DENIED" ? "当前无法审批此调用。"
          : "暂时无法提交审批，请重试。";
      } finally {
        busy.value = false;
      }
    }

    return () => {
      const request = props.request;
      const shell = request.kind === "workspace_shell";
      const operation = request.kind === "operation_request";
      const requested = !shell && request.request_reason !== undefined;
      const action = shell || operation ? "执行" : "写入";
      return h("section", {
        class: "room-human-input",
        "aria-label": operation ? "工具执行申请" : requested ? "Workspace 文件写入申请" :
          shell ? "审批 Workspace Shell 执行" : "审批 Workspace 文件写入",
      }, [
        ...(operation ? [
          h("strong", ["申请执行 ", h("code", request.operation)]),
          h("p", ["服务 ", h("code", request.principal)]),
          h("p", ["声明效果 ", h("code", request.effects.join("、") || "无")]),
          h("p", ["目标 ", h("span", request.target)]),
          h("p", ["影响 ", h("span", request.impact)]),
          h("p", ["宿主限制 ", h("span", request.reason)]),
          h("p", ["Agent 申请理由 ", h("span", request.request_reason)]),
          h("p", ["有效期至 ", new Date(request.expires_at * 1000).toLocaleString()]),
        ] : shell ? [
          h("pre", { "aria-label": "Shell 命令" }, request.command),
          h("p", ["工作目录 ", h("code", request.cwd)]),
          h("p", ["读取范围 ", h("code", request.read_roots.join("、"))]),
          h("p", ["可写范围 ", request.write_roots.length ? h("code", request.write_roots.join("、")) : "无"]),
          h("p", `禁用网络，最长 ${request.timeout_ms / 1000} 秒`),
        ] : [
          requested && h("strong", "申请执行本次文件写入"),
          requested && h("p", ["Workspace 限制 ", h("span", request.reason)]),
          requested && h("p", ["Agent 申请理由 ", h("span", request.request_reason)]),
          h("p", [request.overwrite ? "覆盖文件 " : "创建文件 ", h("code", request.file_path)]),
          h("p", `写入 ${request.bytes} 字节`),
          request.preview && h("pre", request.preview),
          request.truncated && h("p", "仅显示开头 240 个字符"),
        ]),
        props.canRespond && h("div", { class: "project-agent-actions" }, [
          h("button", { type: "button", disabled: busy.value || done.value, onClick: () => void submit(true) },
            requested ? `允许本次${action}` : `批准${action}`),
          h("button", { type: "button", disabled: busy.value || done.value, onClick: () => void submit(false) },
            `拒绝${action}`),
        ]),
        error.value && h("p", { role: "alert" }, error.value),
      ]);
    };
  },
});
