import type { RoomBlock } from "./attachment-data.ts";
import { isRoomBlock, object } from "./attachment-data.ts";

export const turnStateLabels = {
  pending: "等待执行", processing: "执行中", completed: "已完成", failed: "失败", interrupted: "已中断",
} as const;

export interface TurnData {
  readonly sequence: string;
  readonly turn_id: string;
  readonly message_id: string;
  readonly client_request_id: string | null;
  readonly session_id: string;
  readonly state: keyof typeof turnStateLabels;
  readonly text: string;
  readonly blocks?: readonly RoomBlock[];
  readonly error: string | null;
  readonly submitted_at: string | null;
  readonly started_at: string | null;
  readonly finished_at: string | null;
  readonly reply: { readonly message_id: string; readonly text: string } | null;
}

function optionalText(input: unknown): input is string | null {
  return input === null || typeof input === "string";
}

export function turnSequence(input: unknown): input is string {
  return typeof input === "string" && /^[1-9][0-9]{0,18}$/.test(input);
}

export function isTurnData(input: unknown): input is TurnData {
  if (!object(input) || !turnSequence(input.sequence)
      || typeof input.turn_id !== "string" || typeof input.message_id !== "string"
      || typeof input.session_id !== "string"
      || (input.blocks !== undefined && (!Array.isArray(input.blocks) || !input.blocks.every(isRoomBlock)))
      || typeof input.text !== "string" || !optionalText(input.client_request_id)
      || !optionalText(input.error) || !optionalText(input.submitted_at)
      || !optionalText(input.started_at) || !optionalText(input.finished_at)
      || typeof input.state !== "string" || !Object.hasOwn(turnStateLabels, input.state)) return false;
  return input.reply === null || input.state === "completed" && object(input.reply)
    && typeof input.reply.message_id === "string" && typeof input.reply.text === "string";
}
