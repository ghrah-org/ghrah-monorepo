/** 同源标签页只暂存输入摘要与随机请求号，正文、路径及模型配置均不落盘。 */
export async function requestSlot(key: string): Promise<string | undefined> {
  try {
    const bytes = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(key));
    return "ghrah.project-agent-create." +
      Array.from(new Uint8Array(bytes), (b) => b.toString(16).padStart(2, "0")).join("");
  } catch {
    return undefined;
  }
}

export function rememberRequest(slot: string | undefined, current?: string): string {
  let id = current ?? crypto.randomUUID();
  if (slot) {
    try {
      const saved = sessionStorage.getItem(slot);
      if (!current && saved && /^[a-f0-9-]{36}$/.test(saved)) id = saved;
      sessionStorage.setItem(slot, id);
    } catch {
      // 禁用存储时仍由当前表单保留请求号。
    }
  }
  return id;
}

export function forgetRequest(slot: string | undefined) {
  if (slot) {
    try {
      sessionStorage.removeItem(slot);
    } catch {
      // 回执已生效，存储清理失败不改变业务结果。
    }
  }
}

const REJECTED = new Set([
  "INVALID_ARGUMENT", "IDEMPOTENCY_CONFLICT", "PROJECT_ARCHIVED", "TEMPLATE_ARCHIVED",
  "ABILITY_UNAVAILABLE", "ABILITY_MEMBER_NOT_FOUND", "ABILITY_DENIED", "ACCESS_DENIED",
  "TOOL_UNAVAILABLE", "TOOL_NAME_CONFLICT", "AGENT_NAME_CONFLICT", "AGENT_RETIRED",
  "MODEL_UNAVAILABLE", "NOT_FOUND", "INVALID_TOOL_NAME", "INVALID_TOOL_SELECTION",
]);

export function creationFailure(failure: unknown, reason: string) {
  const code = failure instanceof Error && "code" in failure ? failure.code : null;
  if (code === "CREATION_PAUSED") {
    return { pending: false, message: "项目 Agent 创建已暂停。本次未受理新请求，请稍后再试。" };
  }
  if (code === "TEMPLATE_CONFIG_UNSUPPORTED" && failure instanceof Error) {
    return { pending: false, message: failure.message === code
      ? "此修订含无法应用的配置，请先编辑模板。" : failure.message };
  }
  if (typeof code === "string" && REJECTED.has(code)) {
    return { pending: false, message: "本次创建请求被拒绝。" + reason };
  }
  const detail = code === "CREATION_PENDING" && failure instanceof Error && failure.message !== code
    ? failure.message : "";
  return {
    pending: true,
    message: "创建结果待确认。" + detail + "请先核对项目目录，或按原请求重试。修改输入将发起新的创建。",
  };
}
