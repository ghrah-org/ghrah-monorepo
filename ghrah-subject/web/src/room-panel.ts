import type { PropType } from "vue";
import { defineComponent, h, onMounted, ref } from "vue";
import type { ManagementApi, Room } from "./api.ts";
import { room as decodeRoom } from "./api.ts";
import { more, notice, useCommands } from "./controls.ts";
import type { RoomDirectory } from "./room-directory.ts";
import { RoomEditor } from "./room-editor.ts";

export const RoomPanel = defineComponent({
  props: {
    api: { type: Object as PropType<ManagementApi>, required: true },
    projectId: { type: String, required: true },
    archived: { type: Boolean, required: true },
    agentManagement: Boolean,
    openChat: Function as PropType<(room: Room) => void>,
    directory: { type: Object as PropType<RoomDirectory>, required: true },
    onRoomChange: { type: Function as PropType<(room: Room) => void>, required: true },
  },
  setup(props) {
    const name = ref("");
    const command = useCommands(props.api, () => props.directory.read(props.projectId));
    onMounted(() => { void props.directory.read(props.projectId); });

    return () => {
      const list = props.directory.page(props.projectId);
      return h("section", { class: "project-panel", "aria-label": "Room 管理" }, [
        h("h3", "Room 管理"),
        notice(list.error || command.error.value),
        !props.archived && h("form", {
          onSubmit: (event: Event) => {
            event.preventDefault();
            if (!name.value.trim()) return;
            const submitted = name.value;
            void command.run("room-create", { project_id: props.projectId, name: submitted.trim() }, (result) => {
              const created = decodeRoom(result);
              if (created.project_id !== props.projectId) return;
              props.onRoomChange(created);
              if (name.value === submitted) name.value = "";
            }, true);
          },
        }, [
          h("label", [
            "新 Room 名称",
            h("input", {
              required: true, value: name.value,
              onInput: (event: Event) => {
                if (event.target instanceof HTMLInputElement) name.value = event.target.value;
              },
            }),
          ]),
          h("button", { type: "submit", disabled: command.busy.value || !name.value.trim() }, "创建 Room"),
        ]),
        h("ul", { class: "project-records" }, list.items.map((room) => h("li", { key: room.room_id }, [
          h("h4", { "aria-label": room.name }, room.name),
          props.openChat && h("button", { type: "button", onClick: () => props.openChat?.(room) }, "打开聊天"),
          h(RoomEditor, {
            room, api: props.api, directory: props.directory,
            projectArchived: props.archived, agentManagement: props.agentManagement,
            onRoomChange: props.onRoomChange,
          }),
        ]))),
        !list.loading && !list.error && !list.items.length && h("p", "暂无 Room"),
        more(list.next !== null, list.loading, () => props.directory.read(props.projectId, true)),
      ]);
    };
  },
});
