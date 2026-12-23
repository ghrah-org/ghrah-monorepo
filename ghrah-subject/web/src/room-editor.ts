import type { PropType } from "vue";
import { defineComponent, h, onUnmounted, ref, watch } from "vue";
import type { ManagementApi, Room } from "./api.ts";
import { room as decodeRoom } from "./api.ts";
import { notice, useCommands } from "./controls.ts";
import type { RoomDirectory } from "./room-directory.ts";
import { RoomMembersEditor } from "./room-members.ts";

export const RoomEditor = defineComponent({
  props: {
    api: { type: Object as PropType<ManagementApi>, required: true },
    room: { type: Object as PropType<Room>, required: true },
    directory: { type: Object as PropType<RoomDirectory>, required: true },
    projectArchived: Boolean,
    agentManagement: Boolean,
    onRoomChange: { type: Function as PropType<(room: Room) => void>, required: true },
    onArchive: Function as PropType<(room: Room) => void>,
  },
  setup(props) {
    const draft = ref(props.room.name);
    const lifetime = new AbortController();
    watch(() => props.room.name, (name, previous) => {
      if (draft.value === previous) draft.value = name;
    });
    onUnmounted(() => lifetime.abort());

    async function refreshRoom() {
      const { project_id, room_id } = props.room;
      await props.directory.refreshRoom(project_id, room_id, lifetime.signal).catch(() => {});
      if (!lifetime.signal.aborted) await props.directory.read(project_id);
    }

    const command = useCommands(props.api, refreshRoom);

    function accepted(result: unknown) {
      const room = decodeRoom(result);
      if (room.project_id !== props.room.project_id || room.room_id !== props.room.room_id
          || room.revision < props.room.revision) return;
      props.onRoomChange(room);
      if (draft.value.trim() === room.name) draft.value = room.name;
    }

    return () => {
      const { project_id, room_id, revision, archived, name } = props.room;
      const scope = { project_id, room_id, expected_revision: revision };
      const changed = draft.value.trim() && draft.value.trim() !== name;
      return h("div", { class: "room-editor" }, [
        notice(command.error.value),
        archived && h("p", "已归档"),
        !props.projectArchived && !archived && h("form", {
          onSubmit: (event: Event) => {
            event.preventDefault();
            if (changed) void command.run("room-update", { ...scope, name: draft.value }, accepted);
          },
        }, [
          h("label", [
            "Room 名称",
            h("input", {
              name: "name", required: true, value: draft.value,
              onInput: (event: Event) => {
                if (event.target instanceof HTMLInputElement) draft.value = event.target.value;
              },
            }),
          ]),
          h("button", { type: "submit", disabled: !changed || command.busy.value }, "保存 Room"),
        ]),
        props.agentManagement && h(RoomMembersEditor, {
          api: props.api, room: props.room, readonly: props.projectArchived || archived, refreshRoom,
        }),
        !props.projectArchived && h("button", {
          type: "button", disabled: command.busy.value,
          onClick: () => {
            if (!archived && props.onArchive) props.onArchive(props.room);
            else void command.run(archived ? "room-restore" : "room-archive", scope, accepted);
          },
        }, archived ? "恢复 Room" : "归档 Room"),
      ]);
    };
  },
});
