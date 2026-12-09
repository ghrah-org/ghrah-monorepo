import type { PropType } from "vue";
import { defineComponent, h, onMounted, ref } from "vue";
import type { ManagementApi, Project, Room } from "./api.ts";
import { notice } from "./controls.ts";
import type { RoomDirectory } from "./room-directory.ts";
import { RoomEditor } from "./room-editor.ts";

export const RoomDetails = defineComponent({
  props: {
    api: { type: Object as PropType<ManagementApi>, required: true },
    room: { type: Object as PropType<Room>, required: true },
    project: { type: Object as PropType<Project>, required: true },
    directory: { type: Object as PropType<RoomDirectory>, required: true },
    dialogId: { type: String, required: true },
    error: { type: String, default: "" },
    onRoomChange: { type: Function as PropType<(room: Room) => void>, required: true },
    onArchive: { type: Function as PropType<(room: Room) => void>, required: true },
  },
  emits: ["closed"],
  setup(props, { emit, slots }) {
    const dialog = ref<HTMLDialogElement | null>(null);
    const titleId = `${props.dialogId}-title`;

    onMounted(() => { dialog.value?.showModal(); });

    function backdrop(event: MouseEvent) {
      if (event.target === dialog.value) dialog.value?.close();
    }

    return () => h("dialog", {
      id: props.dialogId, ref: dialog, class: "room-details-drawer",
      "aria-labelledby": titleId, onClose: () => emit("closed"), onClick: backdrop,
    }, [
      h("div", { class: "room-details-shell" }, [
        h("header", { class: "room-details-head" }, [
          h("div", [
            h("h2", { id: titleId }, "Room 详情"),
            h("p", props.room.name),
          ]),
          h("button", {
            type: "button", autofocus: true, "aria-label": "关闭 Room 详情", onClick: () => dialog.value?.close(),
          }, "关闭"),
        ]),
        h("div", { class: "room-details-body" }, [
          notice(props.error),
          slots.historyActions?.(),
          h(RoomEditor, {
            room: props.room, api: props.api, directory: props.directory,
            projectArchived: props.project.archived, agentManagement: props.project.agent_management,
            onRoomChange: props.onRoomChange, onArchive: props.onArchive,
          }),
        ]),
      ]),
    ]);
  },
});
