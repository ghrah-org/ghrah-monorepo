interface TurnBase {
  readonly turn_id: string | null;
  readonly delivery_id?: string;
  readonly message_id: string;
  readonly client_request_id: string;
  readonly text: string;
  readonly error: string | null;
}

export type PendingState = "queued" | "running" | "interrupted" | "failed";
export type ChatTurn = TurnBase & (
  | { readonly state: "completed"; readonly reply_id: string; readonly reply: string }
  | { readonly state: PendingState; readonly reply_id: null; readonly reply: null }
);

export interface ChatSnapshot {
  readonly agent_name: string;
  readonly model_endpoint?: string;
  readonly turns: readonly ChatTurn[];
  readonly has_more: boolean;
}

function isRecord(input: unknown): input is Record<string, unknown> {
  return typeof input === "object" && input !== null && !Array.isArray(input);
}

function isPendingState(state: unknown): state is PendingState {
  return state === "queued" || state === "running" || state === "interrupted" || state === "failed";
}

function isTurn(input: unknown): input is ChatTurn {
  if (!isRecord(input) || typeof input.message_id !== "string"
      || (typeof input.turn_id !== "string" && !(input.turn_id === null
        && input.state === "queued" && typeof input.delivery_id === "string"))
      || typeof input.client_request_id !== "string" || typeof input.text !== "string"
      || (typeof input.error !== "string" && input.error !== null)) {
    return false;
  }
  return input.state === "completed"
    ? typeof input.reply_id === "string" && typeof input.reply === "string"
    : isPendingState(input.state) && input.reply_id === null && input.reply === null;
}

/** 从构件宿主返回的 JSON 校验当前 Room 对话的读面。 */
export function decodeSnapshot(input: unknown): ChatSnapshot {
  if (!isRecord(input) || typeof input.agent_name !== "string" || typeof input.has_more !== "boolean"
      || !Array.isArray(input.turns) || !input.turns.every(isTurn)) {
    throw new TypeError("无法读取 Room 对话快照");
  }
  return {
    agent_name: input.agent_name, turns: input.turns, has_more: input.has_more,
    ...(typeof input.model_endpoint === "string" ? { model_endpoint: input.model_endpoint } : {}),
  };
}
