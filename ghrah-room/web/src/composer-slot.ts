import type { ChatSnapshot } from "./chat-data.ts";

/** Room 把当前对话和读回入口交给挂在 composer 插槽中的构件。 */
export interface RoomComposerScope {
  readonly snapshot: ChatSnapshot | null;
  refresh(): Promise<void>;
}

export interface ProjectRoomScope {
  readonly projectId: string;
  readonly roomId: string;
}

export interface ProjectComposerScope extends ProjectRoomScope {
  readonly readOnly: boolean;
  readonly seenRequestIds: ReadonlySet<string>;
  refresh(): Promise<void>;
}
