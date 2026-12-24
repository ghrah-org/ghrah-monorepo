import type { ObserverHost } from "@ghrah/observer-web/host";
import type { PropType } from "vue";
import {
  defineComponent, h, nextTick, onMounted, onUnmounted, ref, renderSlot,
  shallowReactive, shallowRef, useId, watch,
} from "vue";
import type { Project, ProjectNavigationScope, RestartPolicy, Room, ProjectSlotScope } from "./api.ts";
import { managementApi, project, room } from "./api.ts";
import { useAppearance } from "./appearance.ts";
import ProjectComposer from "./composer/project-composer.ts";
import { dockKey, InstanceDock, useInstanceDock } from "./instance-dock.ts";
import Instance from "./instance.ts";
import { notice, useCommands, usePage } from "./controls.ts";
import type { ProjectView } from "./project-navigation.ts";
import { projectViews } from "./project-navigation.ts";
import { ProjectSelector } from "./project-selector.ts";
import { ProjectSettings } from "./project-settings.ts";
import { RoomDetails } from "./room-details.ts";
import { useRoomDirectory } from "./room-directory.ts";
import { RoomNavigation } from "./room-navigation.ts";
import { RoomPanel } from "./room-panel.ts";
import type { ProjectComposerScope, ProjectRoomScope } from "./room/composer-slot.ts";
import ProjectRoom from "./room/project-room.ts";
import { styles } from "./styles.ts";
import { roomWorkspaceStyles } from "./room-workspace-styles.ts";
import { workspaceStyles } from "./workspace-styles.ts";
import { WorkspacePanel } from "./workspace-panel.ts";
import { WorkspaceTabStrip } from "./workspace-tab-strip.ts";
import type { WorkspaceTab } from "./workspace-tabs.ts";
import { initialWorkspace, saveWorkspace, tabKey, useWorkspaceTabs, writeRoomUrl } from "./workspace-tabs.ts";

function isMissing(error: unknown) {
  return error instanceof Error && "code" in error && error.code === "NOT_FOUND";
}

export default defineComponent({
  props: { host: { type: Object as PropType<ObserverHost>, required: true } },
  setup({ host }, { slots }) {
    const api = managementApi(host);
    const projects = usePage(api.projects);
    const rooms = useRoomDirectory(api);
    const initial = initialWorkspace(new URL(window.location.href));
    const tabs = useWorkspaceTabs(initial);
    const selected = ref(initial.selected);
    let selectionVersion = 0;
    const profileTarget = shallowRef<HTMLElement | null>(null);
    const settingsTarget = shallowRef<HTMLElement | null>(null);
    const appearance = useAppearance(host);
    const dock = useInstanceDock(host);
    const workspace = ref<HTMLDivElement | null>(null);
    const roomArchive = shallowRef<Room | null>(null);
    const roomDetails = shallowRef<{ projectId: string; roomId: string } | null>(null);
    const historyArchiveTarget = shallowRef<HTMLElement | null>(null);
    let detailsTrigger: HTMLElement | null = null;
    const archiveDialog = ref<HTMLDialogElement | null>(null);
    const changedRoomProject = ref<string | null>(null);
    const details = shallowReactive(new Map<string, Project>());
    const detailErrors = shallowReactive(new Map<string, string>());
    const detailRequests = new Map<string, AbortController>();
    const panelId = useId();
    const drawerId = useId();

    async function readProject(project_id: string) {
      detailRequests.get(project_id)?.abort();
      const request = new AbortController();
      detailRequests.set(project_id, request);
      detailErrors.delete(project_id);
      try {
        const result = project(await api.call("project-get", { project_id }, request.signal));
        if (!request.signal.aborted && result.project_id === project_id) details.set(project_id, result);
      } catch (error) {
        if (request.signal.aborted) return;
        if (isMissing(error)) {
          details.delete(project_id);
          for (const tab of tabs.tabs.value) {
            if (tab.projectId === project_id) tabs.close(tab);
          }
          if (selected.value === project_id) selected.value = tabs.active.value?.projectId ?? null;
        } else {
          detailErrors.set(project_id, "无法读取项目详情。");
        }
      } finally {
        if (detailRequests.get(project_id) === request) detailRequests.delete(project_id);
      }
    }

    async function refreshTabRoom(tab: Extract<WorkspaceTab, { kind: "room" }>, signal: AbortSignal) {
      try {
        await rooms.refreshRoom(tab.projectId, tab.roomId, signal);
      } catch (error) {
        if (!signal.aborted && isMissing(error)) close(tab);
      }
    }

    watch(selected, (projectId) => {
      selectionVersion += 1;
      if (!projectId) return;
      void readProject(projectId);
      void rooms.read(projectId);
    }, { immediate: true });
    watch(tabs.active, (tab, _, onCleanup) => {
      writeRoomUrl(tab);
      if (workspace.value) workspace.value.scrollTop = 0;
      if (tab && !details.has(tab.projectId) && !detailRequests.has(tab.projectId)) {
        void readProject(tab.projectId);
      }
      if (tab?.kind !== "room") return;
      const request = new AbortController();
      onCleanup(() => request.abort());
      void refreshTabRoom(tab, request.signal);
    }, { immediate: true });
    watch([selected, tabs.tabs, tabs.activeKey], ([selected, tabs, activeKey]) => {
      saveWorkspace({ selected, tabs, activeKey });
    }, { immediate: true });
    const restoreRequest = new AbortController();
    onUnmounted(() => {
      restoreRequest.abort();
      for (const request of detailRequests.values()) request.abort();
    });
    onMounted(() => {
      void projects.read();
      for (const tab of initial.tabs) {
        if (!details.has(tab.projectId) && !detailRequests.has(tab.projectId)) void readProject(tab.projectId);
        if (tab.kind === "room" && tab !== tabs.active.value) void refreshTabRoom(tab, restoreRequest.signal);
      }
    });

    const command = useCommands(api, async () => {
      await projects.read();
      if (tabs.active.value) await readProject(tabs.active.value.projectId);
    });
    const creation = useCommands(api, () => projects.read());
    const roomWrite = useCommands(api, async () => {
      if (changedRoomProject.value) await rooms.read(changedRoomProject.value);
    });

    function selectProject(projectId: string) {
      dock.home();
      if (selected.value === projectId) {
        void readProject(projectId);
        void rooms.read(projectId);
      }
      selected.value = projectId;
    }

    function activate(tab: WorkspaceTab) {
      dock.home();
      selected.value = tab.projectId;
      tabs.activate(tab);
    }

    function close(tab: WorkspaceTab) {
      if (tabs.close(tab) && tabs.active.value) selected.value = tabs.active.value.projectId;
    }

    function selectView(kind: ProjectView) {
      dock.home();
      if (selected.value) tabs.open({ kind, projectId: selected.value });
    }

    function openRoom(record: Room) {
      dock.home();
      rooms.accept(record);
      selected.value = record.project_id;
      tabs.open(details.get(record.project_id)?.room_chat || slots.room
        ? { kind: "room", projectId: record.project_id, roomId: record.room_id }
        : { kind: "rooms", projectId: record.project_id });
    }

    function openDetails(projectId: string, roomId: string) {
      detailsTrigger = document.activeElement instanceof HTMLElement ? document.activeElement : null;
      roomDetails.value = { projectId, roomId };
      void rooms.refreshRoom(projectId, roomId).catch(() => {});
    }

    function closeDetails() {
      roomDetails.value = null;
      const trigger = detailsTrigger;
      detailsTrigger = null;
      void nextTick(() => {
        if (trigger?.isConnected) trigger.focus();
      });
    }

    function manageRoom(record: Room) {
      openRoom(record);
      openDetails(record.project_id, record.room_id);
    }

    function createRoom(name: string, done: () => void) {
      const project_id = selected.value;
      if (!project_id || roomWrite.busy.value) return;
      const version = selectionVersion;
      changedRoomProject.value = project_id;
      void roomWrite.run("room-create", { project_id, name }, (result) => {
        const created = room(result);
        if (created.project_id !== project_id) return;
        rooms.accept(created, true);
        if (selected.value === project_id && selectionVersion === version) {
          openRoom(created);
          done();
        }
      }, true);
    }

    function applyRoom(record: Room) {
      rooms.accept(record, true);
      if (!record.archived) return;
      if (roomDetails.value?.projectId === record.project_id && roomDetails.value.roomId === record.room_id) closeDetails();
      close({ kind: "room", projectId: record.project_id, roomId: record.room_id });
    }

    function askArchive(record: Room) {
      roomArchive.value = record;
      void nextTick(() => archiveDialog.value?.showModal());
    }

    function archiveRoom() {
      const record = roomArchive.value;
      if (!record || roomWrite.busy.value) return;
      archiveDialog.value?.close();
      changedRoomProject.value = record.project_id;
      void roomWrite.run("room-archive", {
        project_id: record.project_id, room_id: record.room_id, expected_revision: record.revision,
      }, (result) => applyRoom(room(result)));
    }

    function create(name: string, description: string, accepted: () => void) {
      return creation.run("project-create", { name, description }, (result) => {
        const created = project(result);
        selectProject(created.project_id);
        tabs.open({ kind: "settings", projectId: created.project_id });
        accepted();
      }, true);
    }

    function tabLabel(tab: WorkspaceTab) {
      const label = tab.kind === "room" ? rooms.get(tab.projectId, tab.roomId)?.name ?? "Room"
        : projectViews.find((view) => view.id === tab.kind)?.title ?? "Project";
      const project = details.get(tab.projectId)?.name
        ?? projects.data.value.items.find((item) => item.project_id === tab.projectId)?.name ?? "Project";
      return { title: label, project };
    }

    return () => {
      const project = selected.value ? details.get(selected.value) ?? null : null;
      const listed = projects.data.value.items;
      const projectItems = project && !listed.some((item) => item.project_id === project.project_id)
        ? [project, ...listed] : listed;
      const tab = tabs.active.value;
      const viewed = tab ? details.get(tab.projectId) : undefined;
      const roomInDrawer = roomDetails.value && rooms.get(roomDetails.value.projectId, roomDetails.value.roomId);
      const projectInDrawer = roomDetails.value && details.get(roomDetails.value.projectId);
      const shownRoom = tab?.kind === "room" ? rooms.get(tab.projectId, tab.roomId) : undefined;
      const detailsOpen = Boolean(roomInDrawer && projectInDrawer && tab?.kind === "room"
        && tab.projectId === roomInDrawer.project_id && tab.roomId === roomInDrawer.room_id);
      const scope: ProjectSlotScope = { project };
      const navigation: ProjectNavigationScope = {
        project, view: tab?.projectId === selected.value && tab.kind !== "room" ? tab.kind : null,
        rooms, profileTarget: profileTarget.value, settingsTarget: settingsTarget.value, appearance,
        selectView, openRoom, manageRoom,
        archiveRoom: askArchive, createRoom,
        creatingRoom: roomWrite.busy.value,
        creationError: changedRoomProject.value === selected.value ? roomWrite.error.value : "",
        activeRoomId: tab?.kind === "room" && tab.projectId === selected.value ? tab.roomId : null,
      };
      const roomScope: ProjectRoomScope | undefined = tab?.kind === "room" ? {
        projectId: tab.projectId, roomId: tab.roomId, viewportKey: tab,
        turnControlEnabled: viewed?.agent_turn_control,
        historyArchiveEnabled: viewed?.room_history_archive,
        memberRevision: shownRoom?.revision, memberCount: shownRoom?.member_summary?.count,
        detailsId: drawerId, detailsOpen,
        openDetails: () => openDetails(tab.projectId, tab.roomId),
      } : undefined;
      const chat = tab && roomScope && (viewed?.room_chat || slots.room)
        ? h("div", { key: tabKey(tab), class: "project-chat-host" }, viewed?.room_chat
            ? [h(ProjectRoom, {
                host, scope: roomScope, historyArchiveTarget: detailsOpen ? historyArchiveTarget.value : null,
              }, {
                composer: (scope: ProjectComposerScope) => h(ProjectComposer, {
                  host, scope, branchSelectionEnabled: viewed.agent_branch_read,
                }),
              })]
            : slots.room?.({ ...roomScope }))
        : null;
      const visual = appearance.view.value;
      const capability = dock.active.value;
      const entries = dock.entries.value;
      const capabilityProject = projectItems.find((item) => item.project_id === selected.value) ?? projectItems[0] ?? null;
      return h("section", {
        class: "subject-project", "aria-label": capability?.label ?? "Project 管理",
        "data-instance-dock": entries.length ? "" : undefined,
        "data-capability-active": capability ? "" : undefined,
        "data-ghrah-color-mode": visual.mode === "system" ? undefined : visual.mode,
        "data-ghrah-text-scale": visual.text_scale === 100 ? undefined : "",
        style: { "--ghrah-text-scale": visual.text_scale / 100 },
      }, [
        h("style", styles + roomWorkspaceStyles + workspaceStyles),
        h(ProjectSelector, {
          projects: projectItems, selected: capability ? undefined : selected.value ?? undefined, error: creation.error.value,
          busy: creation.busy.value, loading: projects.loading.value, hasMore: projects.data.value.next !== null, create,
          onMore: () => projects.read(true), onSelect: selectProject,
        }),
        h("aside", { class: "project-navigation" }, [
          renderSlot(slots, "navigation", { ...navigation }, () => [
            h(RoomNavigation, { key: project?.project_id, scope: navigation }),
            h(Instance, { host, scope: { target: profileTarget.value, settingsTarget: settingsTarget.value, appearance } }),
          ]),
        ]),
        h("div", { ref: profileTarget, class: "project-profile" }),
        h("div", { ref: settingsTarget, class: "project-settings-layer" }),
        entries.length && h(InstanceDock, {
          entries, activeKey: dock.activeKey.value, onSelect: dock.select,
        }),
        h("div", {
          class: "project-workspace",
          "data-visible-background": visual.imageUrl && visual.transparency < 100 ? "" : undefined,
          "data-capability-active": capability ? "" : undefined,
        }, [
          capability && h("div", { class: "project-capability", role: "region", "aria-label": capability.label }, [
            h(capability.view, {
              key: dockKey(capability), host,
              projectId: capabilityProject?.project_id ?? "", projectName: capabilityProject?.name ?? "",
            }),
          ]),
          h("header", { class: "project-workspace-bar" }, [
            tabs.tabs.value.length ? h(WorkspaceTabStrip, {
              tabs: tabs.tabs.value, active: tabs.activeKey.value, panelId, tabLabel, activate, close,
            }) : h("h1", "Project 管理"),
          ]),
          visual.imageUrl && h("img", {
            class: "project-workspace-background", src: visual.imageUrl, alt: "", "aria-hidden": "true",
            style: { opacity: 1 - visual.transparency / 100 },
          }),
          h("div", {
            ref: workspace, id: panelId, role: tab ? "tabpanel" : undefined, tabindex: -1,
            "aria-labelledby": tab ? `${panelId}-${tabKey(tab)}` : undefined,
            class: ["project-workspace-content", chat && "project-workspace-content--chat"],
          }, chat ? [chat] : [
            h("div", { class: "project-management-views" }, [
              notice(projects.error.value || detailErrors.get(tab?.projectId ?? selected.value ?? "") || ""),
              !tab && h("p", { class: "project-empty" }, selected.value ? "从侧栏打开一个 Room 或管理视图。" : "选择项目，或新建项目。"),
              tab?.kind === "room" && h("p", "Room 构件暂不可用。"),
              viewed && tab?.kind === "settings" && h(ProjectSettings, {
                key: viewed.project_id, project: viewed, busy: command.busy.value,
                onSave: (name: string, description: string, on_restart?: RestartPolicy) => command.run("project-update", {
                  project_id: viewed.project_id, expected_revision: viewed.revision, name, description,
                  ...(on_restart === undefined ? {} : { on_restart }),
                }),
                onChangeArchive: () => command.run(viewed.archived ? "project-restore" : "project-archive", {
                  project_id: viewed.project_id, expected_revision: viewed.revision,
                }),
              }),
              viewed && tab?.kind === "rooms" && h(RoomPanel, {
                key: viewed.project_id, api, projectId: viewed.project_id, archived: viewed.archived,
                agentManagement: viewed.agent_management, directory: rooms, onRoomChange: applyRoom,
                openChat: viewed.room_chat || slots.room ? openRoom : undefined,
              }),
              viewed && tab?.kind === "workspaces" && h(WorkspacePanel, {
                key: viewed.project_id, api, projectId: viewed.project_id, archived: viewed.archived,
              }),
              viewed?.agent_management && tab?.kind === "agents" && renderSlot(
                slots, "agent-manager", { project: viewed }, () => [h("p", "AgentManager 暂不可用。")],
              ),
              notice(command.error.value),
            ]),
            slots.project?.(scope),
          ]),
        ]),
        roomInDrawer && projectInDrawer && h(RoomDetails, {
          key: roomInDrawer.room_id, dialogId: drawerId, api, room: roomInDrawer, project: projectInDrawer,
          directory: rooms, onRoomChange: applyRoom, onArchive: askArchive, onClosed: closeDetails,
          error: changedRoomProject.value === roomInDrawer.project_id ? roomWrite.error.value : "",
        }, {
          historyActions: () => h("div", { ref: historyArchiveTarget }),
        }),
        roomArchive.value && h("dialog", {
          ref: archiveDialog, class: "project-create-dialog", "aria-label": "归档 Room",
          onClose: () => { roomArchive.value = null; },
        }, [
          h("p", `归档「${roomArchive.value.name}」？会话历史仍可查看。`),
          h("button", { type: "button", autofocus: true, onClick: () => archiveDialog.value?.close() }, "取消"),
          h("button", { type: "button", onClick: archiveRoom }, "确认归档"),
        ]),
      ]);
    };
  },
});
