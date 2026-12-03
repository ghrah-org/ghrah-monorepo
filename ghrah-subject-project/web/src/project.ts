import type { ObserverHost } from "@ghrah/observer-web/host";
import type { PropType } from "vue";
import { defineComponent, h, onMounted, onUnmounted, ref, renderSlot, shallowRef, vShow, watch, withDirectives } from "vue";
import type { Project, ProjectNavigationScope, ProjectSlotScope } from "./api.ts";
import { managementApi, project } from "./api.ts";
import { AgentPanel } from "./agent-panel.ts";
import Instance from "./instance.ts";
import { notice, useCommands, usePage } from "./controls.ts";
import type { ProjectView } from "./project-navigation.ts";
import { projectNavigation } from "./project-navigation.ts";
import { ProjectSelector } from "./project-selector.ts";
import { ProjectSettings } from "./project-settings.ts";
import { RoomPanel } from "./room-panel.ts";
import { styles } from "./styles.ts";
import { WorkspacePanel } from "./workspace-panel.ts";

export default defineComponent({
  props: { host: { type: Object as PropType<ObserverHost>, required: true } },
  setup({ host }, { slots }) {
    const api = managementApi(host);
    const list = usePage(api.projects);
    const selected = ref<string | null>(null);
    const view = ref<ProjectView>("settings");
    const profileTarget = shallowRef<HTMLElement | null>(null);
    const workspace = ref<HTMLDivElement | null>(null);
    const detail = shallowRef<Project | null>(null);
    const detailError = ref("");
    let detailRequest: AbortController | undefined;

    async function readDetail() {
      detailRequest?.abort();
      const project_id = selected.value;
      detailError.value = "";
      if (!project_id) return;
      const request = new AbortController();
      detailRequest = request;
      try {
        const result = project(await api.call("project-get", { project_id }, request.signal));
        if (!request.signal.aborted && selected.value === project_id) detail.value = result;
      } catch {
        if (!request.signal.aborted && selected.value === project_id) {
          detailError.value = "无法读取项目详情。";
        }
      }
    }

    watch(selected, () => {
      detail.value = null;
      selectView("settings");
      void readDetail();
    });
    onUnmounted(() => { detailRequest?.abort(); });
    onMounted(() => { void list.read(); });
    const command = useCommands(api, async () => {
      await Promise.all([list.read(), readDetail()]);
    });
    const creation = useCommands(api, () => list.read());

    function selectView(next: ProjectView) {
      view.value = next;
      if (workspace.value) workspace.value.scrollTop = 0;
    }

    function create(name: string, description: string, accepted: () => void) {
      return creation.run("project-create", { name, description }, (result) => {
        selected.value = project(result).project_id;
        accepted();
      }, true);
    }

    return () => {
      const active = detail.value?.project_id === selected.value ? detail.value : null;
      const scope: ProjectSlotScope = { project: active };
      const navigation: ProjectNavigationScope = { project: active, view: view.value, selectView, profileTarget: profileTarget.value };
      const extensions = slots.project?.(scope);
      const hasNavigation = Boolean(active || slots.navigation);
      return h("section", { class: "subject-project", "aria-label": "Project 管理" }, [
        h("style", styles),
        h(ProjectSelector, {
          projects: list.data.value.items, selected: selected.value ?? undefined, error: creation.error.value,
          busy: creation.busy.value, loading: list.loading.value, hasMore: list.data.value.next !== null, create,
          onMore: () => list.read(true),
          onSelect: (id: string) => {
            if (selected.value === id) void readDetail();
            else selected.value = id;
          },
        }),
        h("div", { class: "project-navigation", hidden: !hasNavigation }, [
          renderSlot(slots, "navigation", { ...navigation }, () => [
            active && projectNavigation(active.name, view.value, selectView, active.agent_management),
            h(Instance, { host, scope: { target: profileTarget.value } }),
          ]),
        ]),
        h("div", { ref: profileTarget, class: "project-profile" }),
        h("div", { class: "project-workspace" }, [
          h("header", { class: "project-workspace-bar" }, [h("h1", "Project 管理")]),
          h("div", { ref: workspace, class: "project-workspace-content" }, [
            h("div", { class: "project-management-views" }, [
              notice(list.error.value || detailError.value),
              !active && !selected.value && h("p", { class: "project-empty" }, "选择项目，或新建项目。"),
              active && withDirectives(h(ProjectSettings, {
                project: active, busy: command.busy.value,
                onSave: (name: string, description: string) => command.run("project-update", {
                  project_id: active.project_id, expected_revision: active.revision, name, description,
                }),
                onChangeArchive: () => command.run(active.archived ? "project-restore" : "project-archive", {
                  project_id: active.project_id, expected_revision: active.revision,
                }),
              }), [[vShow, view.value === "settings"]]),
              active && withDirectives(h(RoomPanel, {
                key: active.project_id, api, projectId: active.project_id, archived: active.archived,
                agentManagement: active.agent_management,
              }), [[vShow, view.value === "rooms"]]),
              active && withDirectives(h(WorkspacePanel, {
                key: active.project_id, api, projectId: active.project_id, archived: active.archived,
              }), [[vShow, view.value === "workspaces"]]),
              active?.agent_management && view.value === "agents" && h(AgentPanel, {
                key: active.project_id, host, api, projectId: active.project_id, archived: active.archived,
              }),
              notice(command.error.value),
            ]),
            extensions,
          ]),
        ]),
      ]);
    };
  },
});
