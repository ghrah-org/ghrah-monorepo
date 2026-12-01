import type { ObserverHost } from "@ghrah/observer-web/host";
import type { PropType } from "vue";
import { defineComponent, h, onMounted, onUnmounted, ref, shallowRef, watch } from "vue";
import type { Project, ProjectSlotScope } from "./api.ts";
import { managementApi, project } from "./api.ts";
import { field, fieldValue, more, notice, submit, useCommands, usePage } from "./controls.ts";
import { RoomPanel } from "./room-panel.ts";
import { styles } from "./styles.ts";
import { WorkspacePanel } from "./workspace-panel.ts";

export default defineComponent({
  props: { host: { type: Object as PropType<ObserverHost>, required: true } },
  setup({ host }, { slots }) {
    const api = managementApi(host);
    const list = usePage(api.projects);
    const selected = ref<string | null>(null);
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
      void readDetail();
    });
    onUnmounted(() => { detailRequest?.abort(); });
    onMounted(() => { void list.read(); });
    const command = useCommands(api, async () => {
      await Promise.all([list.read(), readDetail()]);
    });

    return () => {
      const active = detail.value?.project_id === selected.value ? detail.value : null;
      const scope: ProjectSlotScope = { project: active };
      return h("section", { class: "subject-project", "aria-label": "Project 管理" }, [
        h("style", styles),
        h("h1", "Project 管理"),
        h("div", { class: "project-layout" }, [
          h("nav", { class: "project-panel", "aria-label": "项目列表" }, [
            h("h2", "项目"),
            notice(list.error.value || command.error.value),
            h("form", { onSubmit: (event: Event) => submit(event, (data, form) =>
              command.run("project-create", {
                name: fieldValue(data, "name"), description: fieldValue(data, "description"),
              }, (result) => {
                form.reset();
                selected.value = project(result).project_id;
              }, true)) }, [
              field("新项目名称", "name"),
              field("新项目描述", "description", "", true),
              h("button", { type: "submit", disabled: command.busy.value }, "创建项目"),
            ]),
            h("ul", list.data.value.items.map((item) => h("li", { key: item.project_id }, [
              h("button", {
                type: "button", "aria-pressed": selected.value === item.project_id,
                onClick: () => {
                  if (selected.value === item.project_id) void readDetail();
                  else selected.value = item.project_id;
                },
              }, item.archived ? `${item.name}（已归档）` : item.name),
            ]))),
            !list.loading.value && !list.error.value && !list.data.value.items.length && h("p", "暂无项目"),
            more(list.data.value.next !== null, list.loading.value, () => list.read(true)),
          ]),
          h("div", { class: "project-panels" }, [
            notice(detailError.value),
            active && h("section", { class: "project-panel", "aria-label": "项目详情" }, [
              h("h2", active.name),
              active.archived ? h("p", "已归档") : h("form", {
                key: `${active.project_id}:${active.revision}`,
                onSubmit: (event: Event) => submit(event, (data) => command.run("project-update", {
                  project_id: active.project_id, expected_revision: active.revision,
                  name: fieldValue(data, "name"), description: fieldValue(data, "description"),
                })),
              }, [
                field("项目名称", "name", active.name),
                field("项目描述", "description", active.description, true),
                h("button", { type: "submit", disabled: command.busy.value }, "保存项目"),
              ]),
              h("button", {
                type: "button", disabled: command.busy.value,
                onClick: () => command.run(active.archived ? "project-restore" : "project-archive", {
                  project_id: active.project_id, expected_revision: active.revision,
                }),
              }, active.archived ? "恢复项目" : "归档项目"),
            ]),
            active && h(RoomPanel, {
              key: active.project_id, api, projectId: active.project_id, archived: active.archived,
            }),
            active && h(WorkspacePanel, {
              key: active.project_id, api, projectId: active.project_id, archived: active.archived,
            }),
            slots.project?.(scope),
          ]),
        ]),
      ]);
    };
  },
});
