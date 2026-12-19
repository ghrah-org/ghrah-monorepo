import { h, onScopeDispose, onUnmounted, ref, shallowRef } from "vue";
import { creationFailure, forgetRequest, rememberRequest, requestSlot } from "./creation-request.ts";
import type { Arguments, ManagementApi, Page } from "./api.ts";

const ERRORS: Record<string, string> = {
  REVISION_CONFLICT: "记录已变化，已尝试刷新，请确认后再提交。",
  PROJECT_ARCHIVED: "请先恢复项目。",
  ROOM_ARCHIVED: "请先恢复 Room。",
  AGENT_ARCHIVED: "请先恢复 Agent。",
  TEMPLATE_ARCHIVED: "该模板已归档，请选择其他模板。",
  ABILITY_UNAVAILABLE: "指定修订的能力已不可用，请检查选择。",
  ABILITY_MEMBER_NOT_FOUND: "该能力成员已不可用。",
  ABILITY_DENIED: "该 Agent 尚未获得此能力。",
  TOOL_UNAVAILABLE: "当前运行环境无法使用此工具。",
  TOOL_NAME_CONFLICT: "此 Agent 已使用该工具名。",
  INVALID_TOOL_NAME: "工具名需要 1 至 64 个字母、数字、下划线或连字符。",
  INVALID_TOOL_SELECTION: "工具选择无效，请检查别名或刷新分支配置。",
  AGENT_NAME_CONFLICT: "Agent 名称已被使用。",
  AGENT_RETIRED: "原 Agent 已进入退役流程。",
  AGENT_CONFIG_CONFLICT: "Agent 配置已变化，已尝试刷新。",
  AGENT_EXECUTION_CONFLICT: "Agent 并发配置已变化，已尝试刷新。",
  AGENT_CONTROL_FAILED: "受管启停失败。请刷新详情查看原因。",
  WORKSPACE_UNAVAILABLE: "Workspace 目录不可用，请检查路径。",
  WORKSPACE_PATH_PROTECTED: "目录与受保护的组件数据重叠。请选择与这些数据分开的目录。",
  ACCESS_DENIED: "当前操作或目录超出管理范围。",
  NOT_FOUND: "管理记录已不可用。",
  INVALID_ARGUMENT: "请检查填写的内容。",
  CONFLICT: "该目录已关联到此项目。",
  SESSION_NAME_CONFLICT: "该 Agent 已有同名上下文。",
  BRANCH_NAME_CONFLICT: "该历史范围已有同名分支。",
  BRANCH_CHANGED: "分支名称已变化，已尝试刷新。",
  BRANCH_SCOPE_CONFLICT: "只有空白且无待处理工作的独立分支可以接入 Room。",
  BRANCH_ARCHIVED: "此分支已归档，历史仍可浏览。",
  BRANCH_DEFAULT: "请先切换 Room 默认分支。",
  AGENT_STATE_UNAVAILABLE: "历史状态所需的内容缺失或损坏，无法继续。",
  BRANCH_FORK_UNAVAILABLE: "该节点的状态暂时无法重建，请重新选择派生点。",
  ACTION_CHAIN_ARCHIVE_UNAVAILABLE: "暂时无法读取节点归档。",
  ACTION_CHAIN_CORRUPT: "无法核对分支的历史节点引用。",
  BRANCH_HEAD_CONFLICT: "分支已新增节点，请刷新分支配置后重试。",
  BRANCH_CONFIGURATION_UNAVAILABLE: "无法读取该分支的配置基线。",
  CONTEXT_BUSY: "Agent 正在执行轮次或压缩上下文，请稍后重试。",
  CONTEXT_CONFLICT: "会话上下文已变化，请重试。",
  STALE_AGENT_RUN: "Agent 的运行实例已变化，请等详情刷新后重试。",
  STALE_DELIVERY: "轮次的领取已变化，已尝试刷新轮次状态。",
  TURN_NOT_PAUSED: "轮次当前未暂停，已尝试刷新轮次状态。",
  ROOM_READ_ONLY: "当前 Agent 无法在原 Room 中继续该轮次。",
  MODEL_UNAVAILABLE: "该 Agent 的模型暂不可用。",
  IDEMPOTENCY_CONFLICT: "请求编号与已有记录冲突。",
};

export function errorText(error: unknown, fallback: string): string {
  const code = error instanceof Error && "code" in error ? error.code : null;
  if (code === "TOOL_NAME_CONFLICT" && error instanceof Error && error.message !== code) return error.message;
  return typeof code === "string" && Object.hasOwn(ERRORS, code) ? ERRORS[code] ?? fallback : fallback;
}

export function usePage<T>(load: (cursor: string | null, signal: AbortSignal) => Promise<Page<T>>) {
  const data = shallowRef<Page<T>>({ items: [], next: null, revision: null });
  const loading = ref(false);
  const error = ref("");
  let request: AbortController | undefined;

  async function read(append = false): Promise<void> {
    const cursor = append ? data.value.next : null;
    if (append && cursor === null) return;
    request?.abort();
    const current = new AbortController();
    request = current;
    loading.value = true;
    error.value = "";
    try {
      const response = await load(cursor, current.signal);
      if (current.signal.aborted) return;
      if (append && response.revision !== data.value.revision) {
        await read();
      } else {
        data.value = { ...response, items: append ? [...data.value.items, ...response.items] : response.items };
      }
    } catch (failure) {
      if (!current.signal.aborted) error.value = errorText(failure, "无法读取管理记录。");
    } finally {
      if (request === current) loading.value = false;
    }
  }

  onUnmounted(() => { request?.abort(); });
  return { data, loading, error, read };
}

export function useCommands(api: ManagementApi, refresh: () => Promise<void | boolean>) {
  const error = ref("");
  const busy = ref(false);
  const lifetime = new AbortController();
  const requests = new Map<string, string>();
  const retryCreation = shallowRef<(() => Promise<void>) | null>(null);
  onScopeDispose(() => { lifetime.abort(); });

  async function run(
    action: string, args: Arguments, success?: (result: unknown) => void, once = false,
  ): Promise<void> {
    if (busy.value) return;
    busy.value = true;
    error.value = "";
    const creation = action === "project-agent-create";
    const key = JSON.stringify([action, args]);
    let slot: string | undefined;
    try {
      let body = args;
      if (once) {
        if (creation && typeof window !== "undefined") slot = await requestSlot(key);
        if (lifetime.signal.aborted) return;
        const request_id = rememberRequest(slot, requests.get(key));
        requests.set(key, request_id);
        body = { ...args, request_id };
      }
      const result = await api.call(action, body, lifetime.signal);
      if (lifetime.signal.aborted) return;
      success?.(result);
      requests.delete(key);
      if (creation) {
        forgetRequest(slot);
        retryCreation.value = null;
      }
      let refreshed = false;
      try {
        refreshed = await refresh() !== false;
      } catch {
        // 业务回执已确认，刷新错误单独提示。
      }
      if (!lifetime.signal.aborted && !refreshed && !error.value) {
        error.value = action === "project-agent-create"
          ? "Agent 已登记，目录或详情刷新失败。请重新读取，无需再次创建。"
          : "操作已确认，刷新失败。请重新读取。";
      }
    } catch (failure) {
      if (lifetime.signal.aborted) return;
      if (creation) {
        const result = creationFailure(failure, errorText(failure, "请核对模板和当前权限。"));
        error.value = result.message;
        retryCreation.value = result.pending ? () => run(action, args, success, true) : null;
        return;
      }
      error.value = errorText(failure, "操作未确认，请刷新后核对结果。");
      if (failure instanceof Error && "code" in failure &&
          (failure.code === "REVISION_CONFLICT" || failure.code === "AGENT_CONFIG_CONFLICT"
           || failure.code === "AGENT_EXECUTION_CONFLICT" || failure.code === "BRANCH_CHANGED"
           || failure.code === "STALE_DELIVERY" || failure.code === "TURN_NOT_PAUSED")) {
        requests.delete(key);
        await refresh();
      }
    } finally {
      busy.value = false;
    }
  }

  return { busy, error, run, retryCreation };
}

export function submit(
  event: Event, operation: (data: FormData, form: HTMLFormElement) => Promise<void>,
): void {
  event.preventDefault();
  if (event.currentTarget instanceof HTMLFormElement) {
    void operation(new FormData(event.currentTarget), event.currentTarget);
  }
}

export function field(label: string, name: string, value = "", optional = false) {
  return h("label", [label, h("input", { name, value, required: !optional })]);
}

export function fieldValue(data: FormData, key: string): string {
  const value = data.get(key);
  return typeof value === "string" ? value : "";
}

export function notice(message: string) {
  return message ? h("p", { role: "alert", class: "project-error" }, message) : null;
}

export function more(available: boolean, busy: boolean, load: () => Promise<void>) {
  return available ? h("button", { type: "button", disabled: busy, onClick: load }, "加载更多") : null;
}
