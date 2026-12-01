import type { ChatSnapshot } from "./chat-data.ts";

/** Room 把当前对话和读回入口交给挂在 composer 插槽中的构件。 */
export interface RoomComposerScope {
  readonly snapshot: ChatSnapshot | null;
  refresh(): Promise<void>;
}
