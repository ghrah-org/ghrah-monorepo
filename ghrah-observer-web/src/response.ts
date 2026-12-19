import type { ObserverRequestError } from "./host-contract.ts";

/** 只有收到的业务回执能说明效果。旧网关可能没有提供证据。 */
function httpError(status: number, data: unknown): ObserverRequestError {
  const payload = data !== null && typeof data === "object" ? data : {};
  const code = "error" in payload && typeof payload.error === "string" ? payload.error : undefined;
  const effect = "effect" in payload && typeof payload.effect === "string" ? payload.effect : undefined;
  const message = "message" in payload && typeof payload.message === "string" ? payload.message : undefined;
  const stage = "stage" in payload ? payload.stage : undefined;
  return Object.assign(new Error(message ?? code ?? `HTTP ${status}`), {
    kind: "http", status, code, effect,
    stage: stage === "begin" || stage === "append" || stage === "finish" ? stage : undefined,
  } as const);
}

/** fetch 和 XHR 都按原文解码，避免把损坏的响应当成 JSON null。 */
export function decodeResponse(status: number, text: string): unknown {
  const ok = status >= 200 && status < 300;
  let value: unknown;
  try {
    value = JSON.parse(text);
  } catch {
    if (!ok) throw httpError(status, null);
    throw Object.assign(new Error("响应不是有效的 JSON"), { kind: "decode", status });
  }
  if (!ok) throw httpError(status, value);
  return value;
}

export function interrupted(signal?: AbortSignal, status?: number): unknown {
  if (signal?.aborted) {
    const reason = signal.reason;
    if (reason instanceof DOMException && reason.name === "AbortError" && Object.isExtensible(reason)) {
      Object.assign(reason, { kind: "aborted" });
    }
    return reason;
  }
  return Object.assign(new Error("连接中断，操作结果未确认"), { kind: "transport", status });
}
