import { computed, shallowRef } from "vue";
import type { ProjectView } from "./project-navigation.ts";

export type WorkspaceTab =
  | { readonly kind: "room"; readonly projectId: string; readonly roomId: string }
  | { readonly kind: ProjectView; readonly projectId: string };

export function tabKey(tab: WorkspaceTab) {
  return tab.kind === "room" ? `room:${tab.projectId}:${tab.roomId}` : `${tab.kind}:${tab.projectId}`;
}

export function roomTabFromUrl(url: URL): WorkspaceTab | null {
  const projectId = url.searchParams.get("project");
  const roomId = url.searchParams.get("room");
  return projectId && roomId && [projectId, roomId].every((id) => /^[a-f0-9]{32}$/.test(id))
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

export function useWorkspaceTabs(initial: WorkspaceTab | null) {
  const tabs = shallowRef<readonly WorkspaceTab[]>(initial ? [initial] : []);
  const activeKey = shallowRef(initial ? tabKey(initial) : null);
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
