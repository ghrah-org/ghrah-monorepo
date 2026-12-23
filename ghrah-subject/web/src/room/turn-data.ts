import type { RoomBlock } from "./attachment-data.ts";
import { isRoomBlock, object } from "./attachment-data.ts";
import { isNodeStatus } from "./card/nodes.ts";
import type { NodeStatus } from "./card/nodes.ts";
import { isHumanInput, type HumanInput } from "./human-input-data.ts";

export const turnStateLabels = {
  pending: "等待执行", processing: "执行中", pausing: "正在暂停", paused: "已暂停",
  resume_queued: "等待继续", completed: "已完成", failed: "失败", interrupted: "已中断",
} as const;

export interface TurnControlTarget {
  readonly turn_id: string;
  readonly delivery_id: string;
  readonly agent_id: string;
  readonly branch_id: string;
  readonly room_id?: string | null;
  readonly instance_id: string | null;
  readonly generation: number;
  readonly state: keyof typeof turnStateLabels;
  readonly pause_mode: "soft" | "hard" | null;
  readonly error: string | null;
}

export interface TurnData extends Omit<TurnControlTarget, "turn_id"> {
  readonly turn_id: string | null;
  readonly iteration?: number | null;
  readonly position?: number | null;
  readonly sequence: string;
  readonly message_id: string;
  readonly client_request_id: string | null;
  readonly text: string;
  readonly blocks?: readonly RoomBlock[];
  readonly detail_pending?: boolean;
  readonly tool_calls?: readonly RoomToolCall[];
  readonly human_input?: HumanInput;
  readonly submitted_at: string | null;
  readonly started_at: string | null;
  readonly finished_at: string | null;
  readonly reply: { readonly message_id: string; readonly text: string } | null;
}

export function deliveryLabel(turn: TurnData): string {
  const state = turnStateLabels[turn.state];
  if (turn.turn_id === null && turn.state === "pending") return state + " · 消息待消费";
  if (turn.position && turn.iteration != null) return state + ` · 补充 · 第 ${turn.iteration + 1} 次迭代`;
  return state;
}

interface RoomToolCall {
  readonly call_id: string;
  readonly name: string;
  readonly state: NodeStatus;
  readonly error: string | null;
}

function isRoomToolCall(input: unknown): input is RoomToolCall {
  return object(input) && typeof input.call_id === "string" && typeof input.name === "string"
    && isNodeStatus(input.state) && optionalText(input.error);
}

function optionalText(input: unknown): input is string | null {
  return input === null || typeof input === "string";
}

export function turnSequence(input: unknown): input is string {
  return typeof input === "string" && /^[1-9][0-9]{0,18}$/.test(input);
}

/** 同一轮次可能有多条补充投递，重新领取后也不能复用上一次的回执。 */
export function sameExecution(left: TurnControlTarget | TurnData, right: TurnControlTarget | TurnData): boolean {
  return left.room_id === right.room_id && left.agent_id === right.agent_id
    && left.branch_id === right.branch_id && left.delivery_id === right.delivery_id
    && left.turn_id === right.turn_id && left.generation === right.generation
    && left.instance_id === right.instance_id;
}

export function sameTurn(left: TurnData, right: TurnData): boolean {
  return sameExecution(left, right) && left.sequence === right.sequence
    && left.message_id === right.message_id && left.client_request_id === right.client_request_id;
}

export function isTurnControlTarget(input: unknown): input is TurnControlTarget {
  return object(input) && typeof input.turn_id === "string"
    && (input.position === undefined || input.position === 0) && validAddress(input);
}

function validAddress(input: Record<string, unknown>) {
  return typeof input.delivery_id === "string"
    && typeof input.agent_id === "string"
    && (input.room_id === undefined || optionalText(input.room_id))
    && typeof input.branch_id === "string" && optionalText(input.instance_id)
    && typeof input.generation === "number" && Number.isSafeInteger(input.generation)
    && input.generation >= 0 && (input.pause_mode === null || input.pause_mode === "soft" || input.pause_mode === "hard")
    && optionalText(input.error) && typeof input.state === "string" && Object.hasOwn(turnStateLabels, input.state);
}

export function isTurnData(input: unknown): input is TurnData {
  if (!object(input) || !turnSequence(input.sequence)
      || typeof input.message_id !== "string"
      || (input.blocks !== undefined && (!Array.isArray(input.blocks) || !input.blocks.every(isRoomBlock)))
      || (input.detail_pending !== undefined && typeof input.detail_pending !== "boolean")
      || (input.tool_calls !== undefined && (!Array.isArray(input.tool_calls) || !input.tool_calls.every(isRoomToolCall)))
      || (input.human_input !== undefined && !isHumanInput(input.human_input))
      || typeof input.text !== "string" || !optionalText(input.client_request_id)
      || !optionalText(input.submitted_at)
      || !optionalText(input.started_at) || !optionalText(input.finished_at)
      || !validAddress(input) || !optionalText(input.turn_id)
      || (input.turn_id === null && !["pending", "failed", "interrupted"].includes(String(input.state)))
      || (input.iteration != null && (typeof input.iteration !== "number"
        || !Number.isSafeInteger(input.iteration) || input.iteration < 0))
      || (input.position != null && (typeof input.position !== "number"
        || !Number.isSafeInteger(input.position) || input.position < 0))) return false;
  return input.reply === null || input.state === "completed" && object(input.reply)
    && typeof input.reply.message_id === "string" && typeof input.reply.text === "string";
}
