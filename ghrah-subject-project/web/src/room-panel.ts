import type { PropType } from "vue";
import { defineComponent, h, onMounted, onUnmounted } from "vue";
import type { ManagementApi } from "./api.ts";
import { field, fieldValue, more, notice, submit, useCommands, usePage } from "./controls.ts";
import { RoomMembersEditor } from "./room-members.ts";

export const RoomPanel = defineComponent({
  props: {
    api: { type: Object as PropType<ManagementApi>, required: true },
    projectId: { type: String, required: true },
    archived: { type: Boolean, required: true },
    agentManagement: Boolean,
    openChat: Function as PropType<(roomId: string) => void>,
  },
  setup(props) {
    const list = usePage((cursor, signal) => props.api.rooms(props.projectId, cursor, signal));
    const command = useCommands(props.api, () => list.read());
    const lifetime = new AbortController();
    onMounted(() => { void list.read(); });
    onUnmounted(() => lifetime.abort());

    async function refreshRoom(roomId: string) {
      const room = await props.api.room(props.projectId, roomId, lifetime.signal);
      if (lifetime.signal.aborted) return;
      const page = list.data.value;
      list.data.value = { ...page, items: page.items.map((item) => item.room_id === roomId ? room : item) };
    }

    return () => h("section", { class: "project-panel", "aria-label": "Room 管理" }, [
      h("h3", "Room 管理"),
      notice(list.error.value || command.error.value),
      !props.archived && h("form", { onSubmit: (event: Event) => submit(event, (data, form) =>
        command.run("room-create", { project_id: props.projectId, name: fieldValue(data, "name") },
          () => form.reset(), true)) }, [
        field("新 Room 名称", "name"),
        h("button", { type: "submit", disabled: command.busy.value }, "创建 Room"),
      ]),
      h("ul", { class: "project-records" }, list.data.value.items.map((room) => {
        const key = { project_id: props.projectId, room_id: room.room_id, expected_revision: room.revision };
        return h("li", { key: room.room_id }, [
          h("h4", room.name),
          room.archived && h("p", "已归档"),
          props.openChat && h("button", {
            type: "button", onClick: () => props.openChat?.(room.room_id),
          }, "打开聊天"),
          !props.archived && !room.archived && h("form", {
            key: room.revision,
            onSubmit: (event: Event) => submit(event, (data) =>
              command.run("room-update", { ...key, name: fieldValue(data, "name") })),
          }, [
            field("Room 名称", "name", room.name),
            h("button", { type: "submit", disabled: command.busy.value }, "保存 Room"),
          ]),
          !props.archived && h("button", {
            type: "button", disabled: command.busy.value,
            onClick: () => command.run(room.archived ? "room-restore" : "room-archive", key),
          }, room.archived ? "恢复 Room" : "归档 Room"),
          props.agentManagement && h(RoomMembersEditor, {
            api: props.api, room, readonly: props.archived || room.archived, refreshRoom: () => refreshRoom(room.room_id),
          }),
        ]);
      })),
      !list.loading.value && !list.error.value && !list.data.value.items.length && h("p", "暂无 Room"),
      more(list.data.value.next !== null, list.loading.value, () => list.read(true)),
    ]);
  },
});
