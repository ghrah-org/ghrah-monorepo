import { fields, identity } from "./protocol.ts";
import type { Instance } from "./topology.ts";

type RequestState = "pending" | "refused" | "unknown" | null;

interface NativeWindow {
  readonly stream?: string;
  readonly mapping: number;
  readonly title: string;
  readonly close: RequestState;
}

export interface NativeSession {
  readonly phase: "starting" | "running" | "syncing" | "display_lost";
  readonly exit: RequestState;
  readonly windows: ReadonlyMap<string, NativeWindow>;
}

function request(value: unknown): value is RequestState {
  return value === null || value === "pending" || value === "refused" || value === "unknown";
}

export function waiting(state: RequestState | undefined) {
  return state === "pending" || state === "unknown";
}

/** 只接受与所有权树逐一匹配的会话和窗口，不从标题或窗口顺序关联。 */
export function readSessions(rows: unknown, apps: readonly Instance[]): Instance[] | null {
  if (!Array.isArray(rows)) return null;
  const owners = new Map(apps.filter(a => a.native).map(a => [a.id, a]));
  const sessions = new Map<string, NativeSession>();
  const streams = new Set<string>();
  for (const row of rows) {
    if (!fields(row, ["instance", "phase", "exit", "windows"]) || !identity(row.instance)
      || !request(row.exit) || !Array.isArray(row.windows)) return null;
    const app = owners.get(row.instance);
    const { phase } = row;
    if (!app || sessions.has(app.id) || app.windows.length !== row.windows.length
      || (phase !== "starting" && phase !== "running" && phase !== "syncing" && phase !== "display_lost")
      || ((phase === "starting" || phase === "display_lost") && row.windows.length)) return null;
    const mappings = new Set<number>();
    const windows = new Map<string, NativeWindow>();
    for (const win of row.windows) {
      if (!fields(win, ["surface", "mapping", "title", "close", "stream"]) || !identity(win.surface)
        || typeof win.title !== "string" || !request(win.close) || windows.has(win.surface)
        || typeof win.mapping !== "number" || !Number.isSafeInteger(win.mapping)
        || win.mapping <= 0 || mappings.has(win.mapping)) return null;
      if (win.stream !== undefined) {
        if (phase !== "running" || !identity(win.stream) || streams.has(win.stream)) return null;
        streams.add(win.stream);
      }
      mappings.add(win.mapping);
      windows.set(win.surface, { stream: win.stream, mapping: win.mapping, title: win.title, close: win.close });
    }
    if (!app.windows.every(win => windows.has(win.id))) return null;
    sessions.set(app.id, { phase, exit: row.exit, windows });
  }
  if (sessions.size !== owners.size) return null;
  return apps.map(app => app.native ? { ...app, session: sessions.get(app.id)! } : app);
}
