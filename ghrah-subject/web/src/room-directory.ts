import { onUnmounted, shallowReactive } from "vue";
import type { ManagementApi, Room } from "./api.ts";
import { errorText } from "./controls.ts";

interface RoomPage {
  readonly ids: readonly string[];
  readonly next: string | null;
  readonly paged: boolean;
  readonly loading: boolean;
  readonly error: string;
}

const empty: RoomPage = { ids: [], next: null, paged: false, loading: false, error: "" };

export function useRoomDirectory(api: ManagementApi) {
  const records = shallowReactive(new Map<string, Room>());
  const pages = shallowReactive(new Map<string, RoomPage>());
  const requests = new Map<string, AbortController>();
  const lifetime = new AbortController();

  function get(projectId: string, roomId: string) {
    const room = records.get(roomId);
    return room?.project_id === projectId ? room : undefined;
  }

  function accept(room: Room, insert = false) {
    const previous = get(room.project_id, room.room_id);
    if (previous && previous.revision > room.revision) return;
    records.set(room.room_id, {
      ...room, member_summary: room.member_summary ?? previous?.member_summary,
    });
    if (!insert) return;
    const page = pages.get(room.project_id) ?? empty;
    if (!page.ids.includes(room.room_id)) {
      pages.set(room.project_id, { ...page, ids: [...page.ids, room.room_id].sort() });
    }
  }

  function page(projectId: string) {
    const value = pages.get(projectId) ?? empty;
    return {
      ...value,
      items: value.ids.flatMap((id) => {
        const room = get(projectId, id);
        return room ? [room] : [];
      }),
    };
  }

  async function read(projectId: string, append = false) {
    const previous = pages.get(projectId) ?? empty;
    const cursor = append ? previous.next : null;
    if (append && cursor === null) return;
    requests.get(projectId)?.abort();
    const request = new AbortController();
    requests.set(projectId, request);
    pages.set(projectId, { ...previous, loading: true, error: "" });
    try {
      const result = await api.rooms(projectId, cursor, request.signal);
      if (request.signal.aborted) return;
      const ids = new Set(pages.get(projectId)?.ids);
      for (const room of result.items) {
        if (room.project_id !== projectId) continue;
        accept(room);
        ids.add(room.room_id);
      }
      // 刷新首页时保留已读取的后续页，续页仍沿原游标走。
      const next = append || !previous.paged ? result.next : previous.next;
      pages.set(projectId, { ids: [...ids].sort(), next, paged: append || previous.paged, loading: false, error: "" });
    } catch (failure) {
      if (!request.signal.aborted) {
        if (failure instanceof Error && "code" in failure
            && (failure.code === "ACCESS_DENIED" || failure.code === "NOT_FOUND")) {
          for (const [id, room] of records) if (room.project_id === projectId) records.delete(id);
          pages.delete(projectId);
        }
        pages.set(projectId, {
          ...(pages.get(projectId) ?? empty), loading: false,
          error: errorText(failure, "无法读取 Room 列表。"),
        });
      }
    } finally {
      if (requests.get(projectId) === request) requests.delete(projectId);
    }
  }

  async function refreshRoom(projectId: string, roomId: string, signal = lifetime.signal) {
    const room = await api.room(projectId, roomId, signal);
    if (!signal.aborted && room.project_id === projectId && room.room_id === roomId) accept(room);
    return room;
  }

  onUnmounted(() => {
    lifetime.abort();
    for (const request of requests.values()) request.abort();
  });

  return { get, accept, page, read, refreshRoom };
}

export type RoomDirectory = ReturnType<typeof useRoomDirectory>;
