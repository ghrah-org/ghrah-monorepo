import type { ObserverHost } from "@ghrah/observer-web/host";
import type { ProjectRoomAddress } from "./composer-slot.ts";

export interface Attachment {
  readonly attachment_id: string;
  readonly filename: string;
  readonly mime: string;
  readonly size: number;
}

export type RoomBlock =
  | { readonly type: "text"; readonly text: string }
  | { readonly type: "image" | "file"; readonly attachment_id: string };

export const MAX_ATTACHMENT_BYTES = 8 * 1024 * 1024;
export const MAX_ROOM_BLOCKS = 8;

export function object(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

export function attachmentId(value: unknown): value is string {
  return typeof value === "string" && /^[0-9a-f]{32}$/.test(value);
}

export function isAttachment(value: unknown): value is Attachment {
  return object(value) && attachmentId(value.attachment_id)
    && typeof value.filename === "string" && typeof value.mime === "string"
    && typeof value.size === "number" && Number.isSafeInteger(value.size)
    && value.size > 0 && value.size <= MAX_ATTACHMENT_BYTES;
}

export function isRoomBlock(value: unknown): value is RoomBlock {
  return object(value) && (value.type === "text" ? typeof value.text === "string"
    : (value.type === "image" || value.type === "file") && attachmentId(value.attachment_id));
}

export function attachmentScope(scope: ProjectRoomAddress) {
  return { project_id: scope.projectId, room_id: scope.roomId };
}

interface Part extends Attachment {
  readonly data: string;
  readonly next_offset: number | null;
}

export async function readPart(
  host: ObserverHost, scope: ProjectRoomAddress, id: string, offset: number, signal: AbortSignal,
): Promise<Part> {
  const result = await host.request("/api/project-room/attachment-read", "POST", {
    signal, body: { ...attachmentScope(scope), attachment_id: id, offset },
  });
  if (!object(result) || !isAttachment(result) || result.attachment_id !== id
      || result.offset !== offset || typeof result.data !== "string"
      || !(result.next_offset === null || typeof result.next_offset === "number"
        && Number.isSafeInteger(result.next_offset) && result.next_offset > offset
        && result.next_offset < result.size)) throw new Error("附件读取回执无效");
  const length = atob(result.data).length;
  const end = offset + length;
  if (!length || length > 32 * 1024 || end > result.size
      || result.next_offset !== (end === result.size ? null : end)) throw new Error("附件读取不完整");
  return {
    attachment_id: result.attachment_id, filename: result.filename, mime: result.mime,
    size: result.size, data: result.data, next_offset: result.next_offset,
  };
}

export async function readAttachment(
  host: ObserverHost, scope: ProjectRoomAddress, id: string, signal: AbortSignal, first?: Part,
): Promise<Blob> {
  const initial = first ?? await readPart(host, scope, id, 0, signal);
  const bytes = new Uint8Array(initial.size);
  let current = initial;
  let offset = 0;
  while (true) {
    const part = atob(current.data);
    const end = offset + part.length;
    if (!part.length || end > bytes.length || current.size !== initial.size || current.mime !== initial.mime
        || current.attachment_id !== id || current.filename !== initial.filename
        || current.next_offset !== (end === bytes.length ? null : end)) throw new Error("附件读取不完整");
    for (let index = 0; index < part.length; index += 1) bytes[offset + index] = part.charCodeAt(index);
    if (end === bytes.length) return new Blob([bytes], { type: initial.mime });
    offset = end;
    current = await readPart(host, scope, id, offset, signal);
  }
}
