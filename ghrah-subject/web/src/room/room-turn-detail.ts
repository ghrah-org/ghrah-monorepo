import type { ObserverHost } from "@ghrah/observer-web/host";
import { object } from "./attachment-data.ts";
import type { ProjectRoomAddress } from "./composer-slot.ts";
import { isTurnData, type TurnData } from "./turn-data.ts";

export async function readTurnDetail(
  host: ObserverHost, room: ProjectRoomAddress, turn: TurnData, signal: AbortSignal,
): Promise<TurnData> {
  try {
    return await readVersion(host, room, turn, signal);
  } catch (error) {
    if (signal.aborted || !object(error) || error.code !== "STALE_REFERENCE") throw error;
    // 旧版本字节和解码器一起丢弃。持续变化时交还手动重试，避免无限请求。
    return readVersion(host, room, turn, signal);
  }
}

async function readVersion(
  host: ObserverHost, room: ProjectRoomAddress, turn: TurnData, signal: AbortSignal,
): Promise<TurnData> {
  const decoder = new TextDecoder("utf-8", { fatal: true });
  const chunks: string[] = [];
  let offset = 0;
  let version: string | null = null;
  while (true) {
    const result = await host.request("/api/project-room/transcript", "POST", {
      body: {
        project_id: room.projectId, room_id: room.roomId,
        detail: { agent_id: turn.agent_id, delivery_id: turn.delivery_id, offset, version },
      },
      signal,
    });
    if (!object(result) || typeof result.data !== "string" || result.offset !== offset
        || typeof result.version !== "string" || (version !== null && result.version !== version)) {
      throw new TypeError("无效的 Room 轮次详情");
    }
    version = result.version;
    const bytes = Uint8Array.from(atob(result.data), (character) => character.charCodeAt(0));
    const more = result.next_offset !== null;
    chunks.push(decoder.decode(bytes, { stream: more }));
    if (!more) break;
    if (!bytes.length || result.next_offset !== offset + bytes.length)
      throw new TypeError("无效的 Room 轮次详情游标");
    offset += bytes.length;
  }
  const detail: unknown = JSON.parse(chunks.join(""));
  if (!isTurnData(detail) || detail.delivery_id !== turn.delivery_id || detail.agent_id !== turn.agent_id
      || detail.room_id !== room.roomId || detail.branch_id !== turn.branch_id
      || detail.message_id !== turn.message_id || (turn.turn_id !== null && detail.turn_id !== turn.turn_id))
    throw new TypeError("轮次详情与所请求的记录不符");
  return detail;
}
