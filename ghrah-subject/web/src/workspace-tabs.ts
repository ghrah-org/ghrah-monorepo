import { computed, shallowRef } from "vue";
import { projectViews, type ProjectView } from "./project-navigation.ts";

export type WorkspaceTab =
  | { readonly kind: "room"; readonly projectId: string; readonly roomId: string }
  | { readonly kind: ProjectView; readonly projectId: string };

interface WorkspaceState {
  readonly selected: string | null;
  readonly tabs: readonly WorkspaceTab[];
  readonly activeKey: string | null;
}

const STORAGE_KEY = "ghrah.subject.workspace.v1";
const EMPTY: WorkspaceState = { selected: null, tabs: [], activeKey: null };

function isResourceId(value: unknown): value is string {
  return typeof value === "string" && /^[a-f0-9]{32}$/.test(value);
}

function decodeTab(value: unknown): WorkspaceTab | undefined {
  if (!value || typeof value !== "object"
      || !("projectId" in value) || !isResourceId(value.projectId)
      || !("kind" in value)) return;
  const { projectId, kind } = value;
  if (kind === "room" && "roomId" in value && isResourceId(value.roomId)) {
    return { kind, projectId, roomId: value.roomId };
  }
  const view = projectViews.find((view) => view.id === kind);
  if (view) return { kind: view.id, projectId };
}

function readWorkspace(): WorkspaceState {
  try {
    const saved: unknown = JSON.parse(localStorage.getItem(STORAGE_KEY) ?? "null");
    if (!saved || typeof saved !== "object" || !("tabs" in saved) || !Array.isArray(saved.tabs)) return EMPTY;
    const tabs = new Map<string, WorkspaceTab>();
    for (const entry of saved.tabs) {
      const tab = decodeTab(entry);
      if (tab) tabs.set(tabKey(tab), tab);
    }
    const requested = "activeKey" in saved && typeof saved.activeKey === "string"
      ? tabs.get(saved.activeKey) : undefined;
    const active = requested ?? tabs.values().next().value;
    const selected = "selected" in saved && isResourceId(saved.selected)
      ? saved.selected : active?.projectId ?? null;
    return { selected, tabs: [...tabs.values()], activeKey: active ? tabKey(active) : null };
  } catch {
    return EMPTY;
  }
}

export function initialWorkspace(url: URL): WorkspaceState {
  const saved = readWorkspace();
  const room = roomTabFromUrl(url);
  if (!room) return saved;
  const activeKey = tabKey(room);
  // 当前 Room 自己写入地址栏，刷新时仍要保留用户最后选中的侧栏项目。
  if (saved.activeKey === activeKey) return saved;
  const tabs = saved.tabs.some((tab) => tabKey(tab) === activeKey) ? saved.tabs : [...saved.tabs, room];
  return { selected: room.projectId, tabs, activeKey };
}

export function saveWorkspace(state: WorkspaceState) {
  try { localStorage.setItem(STORAGE_KEY, JSON.stringify(state)); } catch { /* 浏览器可能禁用存储。 */ }
}

export function tabKey(tab: WorkspaceTab) {
  return tab.kind === "room" ? `room:${tab.projectId}:${tab.roomId}` : `${tab.kind}:${tab.projectId}`;
}

function roomTabFromUrl(url: URL): WorkspaceTab | null {
  const projectId = url.searchParams.get("project");
  const roomId = url.searchParams.get("room");
  return isResourceId(projectId) && isResourceId(roomId)
    ? { kind: "room", projectId, roomId } : null;
}

export function writeRoomUrl(tab: WorkspaceTab | null) {
  const url = new URL(window.location.href);
  if (tab?.kind === "room") {
    url.searchParams.set("project", tab.projectId);
    url.searchParams.set("room", tab.roomId);
  } else if (roomTabFromUrl(url)) {
    url.searchParams.delete("project");
    url.searchParams.delete("room");
  }
  if (url.href !== window.location.href) window.history.replaceState(null, "", url);
}

export function useWorkspaceTabs(initial: WorkspaceState) {
  const tabs = shallowRef(initial.tabs);
  const activeKey = shallowRef(initial.activeKey);
  const active = computed(() => tabs.value.find((tab) => tabKey(tab) === activeKey.value) ?? null);

  function open(tab: WorkspaceTab) {
    const key = tabKey(tab);
    if (!tabs.value.some((item) => tabKey(item) === key)) tabs.value = [...tabs.value, tab];
    activate(tab);
  }

  function activate(tab: WorkspaceTab) {
    activeKey.value = tabKey(tab);
  }

  function close(tab: WorkspaceTab) {
    const key = tabKey(tab);
    const index = tabs.value.findIndex((item) => tabKey(item) === key);
    if (index < 0) return false;
    tabs.value = tabs.value.filter((item) => tabKey(item) !== key);
    if (activeKey.value !== key) return false;
    const next = tabs.value[Math.min(index, tabs.value.length - 1)];
    activeKey.value = next ? tabKey(next) : null;
    return true;
  }

  return { tabs, active, activeKey, open, activate, close };
}
