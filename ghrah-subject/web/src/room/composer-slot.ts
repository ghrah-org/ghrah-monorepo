import type { ChatSnapshot } from "./chat-data.ts";

/** Room 把当前对话和读回入口交给挂在 composer 插槽中的构件。 */
export interface RoomComposerScope {
  readonly snapshot: ChatSnapshot | null;
  refresh(): Promise<void>;
}

export interface ProjectRoomAddress {
  readonly projectId: string;
  readonly roomId: string;
}

export interface ProjectRoomScope extends ProjectRoomAddress {
  readonly turnControlEnabled?: boolean;
  readonly historyArchiveEnabled?: boolean;
  readonly viewportKey?: object;
  readonly memberRevision?: number;
  readonly memberCount?: number;
  readonly detailsId?: string;
  readonly detailsOpen?: boolean;
  openDetails?(): void;
}

export interface ProjectComposerScope extends ProjectRoomAddress {
  readonly attachmentsEnabled?: boolean;
  readonly memberRevision?: number;
  readonly readOnly: boolean;
  readonly seenRequestIds: ReadonlySet<string>;
  refresh(): Promise<void>;
}
