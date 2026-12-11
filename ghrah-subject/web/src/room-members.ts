import type { PropType } from "vue";
import { computed, defineComponent, h, ref } from "vue";
import { agentManagerApi } from "./agent-manager-client.ts";
import type { ManagementApi, Room } from "./api.ts";
import {
  fieldValue,
  more,
  notice,
  submit,
  useCommands,
  usePage,
} from "./controls.ts";

export const RoomMembersEditor = defineComponent({
  props: {
    api: { type: Object as PropType<ManagementApi>, required: true },
    room: { type: Object as PropType<Room>, required: true },
    readonly: Boolean,
    refreshRoom: {
      type: Function as PropType<() => Promise<void>>,
      required: true,
    },
  },
  setup(props) {
    const members = usePage((cursor, signal) => {
      const { project_id, room_id } = props.room;
      return props.api.roomMembers(project_id, room_id, cursor, signal);
    });
    const agents = usePage((cursor, signal) =>
      props.api.agents(props.room.project_id, cursor, signal),
    );
    const candidate = ref("");
    const joinChoice = ref("");
    const join = usePage((cursor, signal) => agentManagerApi(props.api).joinBranches(
      { project_id: props.room.project_id, agent_id: candidate.value },
      props.room.room_id, cursor, signal,
    ));
    const command = useCommands(props.api, async () => {
      await Promise.all([members.read(), props.refreshRoom()]);
    });

    const candidates = computed(() => {
      const current = new Set(
        members.data.value.items.map(({ agent_id }) => agent_id),
      );
      return agents.data.value.items.filter(
        (agent) => !agent.archived && !current.has(agent.agent_id),
      );
    });

    function change(
      action: "room-member-add" | "room-member-remove",
      agentId: string,
      options: { choice: string; name: string } | null = null,
    ) {
      const { project_id, room_id, revision } = props.room;
      const [kind, selected] = options?.choice.split(":") ?? [];
      return command.run(action, {
        project_id, room_id, agent_id: agentId, expected_revision: revision,
        ...(kind === "new" ? { branch_name: options?.name ?? "" } : {}),
        ...(selected ? { branch_id: selected, attach_independent: kind === "attach" } : {}),
      }, () => {
        if (action === "room-member-add") {
          candidate.value = "";
          joinChoice.value = "";
        }
      }, kind === "new");
    }

    function selectAgent(event: Event) {
      candidate.value = (event.target as HTMLSelectElement).value;
      joinChoice.value = "";
      if (candidate.value) void join.read();
    }

    function open(event: Event) {
      if (
        !(event.currentTarget instanceof HTMLDetailsElement) ||
        !event.currentTarget.open
      )
        return;
      void members.read();
      if (!props.readonly) void agents.read();
    }

    return () =>
      h("details", { onToggle: open }, [
        h("summary", "Room 成员"),
        notice(
          members.error.value || agents.error.value || command.error.value,
        ),
        h(
          "ul",
          { class: "project-records", "aria-label": "当前成员" },
          members.data.value.items.map((member) =>
            h("li", { key: member.agent_id }, [
              h("span", member.name),
              member.archived && h("span", "已归档"),
              !props.readonly &&
                h(
                  "button",
                  {
                    type: "button",
                    disabled: command.busy.value,
                    "aria-label": `移除 ${member.name}`,
                    onClick: () =>
                      change("room-member-remove", member.agent_id),
                  },
                  "移除",
                ),
            ]),
          ),
        ),
        more(members.data.value.next !== null, members.loading.value, () =>
          members.read(true),
        ),
        !members.loading.value &&
          !members.error.value &&
          !members.data.value.items.length &&
          h("p", "暂无成员"),
        !props.readonly &&
          h(
            "form",
            {
              onSubmit: (event: Event) =>
                submit(event, (data) =>
                  change("room-member-add", fieldValue(data, "agent"), {
                    choice: joinChoice.value, name: fieldValue(data, "branchName"),
                  }),
                ),
            },
            [
              h("label", [
                "项目内 Agent",
                h("select", { name: "agent", required: true, value: candidate.value, onChange: selectAgent }, [
                  h("option", { value: "" }, "选择 Agent"),
                  ...candidates.value.map(({ agent_id, name }) =>
                    h("option", { key: agent_id, value: agent_id }, name),
                  ),
                ]),
              ]),
              candidate.value && h("label", ["加入时使用分支", h("select", {
                value: joinChoice.value,
                onChange: (event: Event) => { joinChoice.value = (event.target as HTMLSelectElement).value; },
              }, [
                h("option", { value: "" }, "使用 Core 默认分支"),
                h("option", { value: "new" }, "新建空白 Room 分支"),
                ...(!join.loading.value ? join.data.value.items : []).map((branch) => h("option", {
                  key: branch.branch_id, value: (branch.attachable ? "attach:" : "room:") + branch.branch_id,
                }, branch.attachable ? branch.name + "（接入独立分支）" : branch.name)),
              ])]),
              candidate.value && joinChoice.value === "new" && h("label", [
                "Room 分支名称", h("input", { name: "branchName", maxlength: 128, required: true }),
              ]),
              candidate.value && join.data.value.next !== null && h("button", {
                type: "button", disabled: join.loading.value, onClick: () => join.read(true),
              }, "加载更多候选分支"),
              candidate.value && join.error.value && h("button", {
                type: "button", disabled: join.loading.value, onClick: () => join.read(),
              }, "重试读取候选分支"),
              h(
                "button",
                {
                  type: "submit",
                  disabled: command.busy.value || !candidates.value.length,
                },
                "加入 Room",
              ),
              more(agents.data.value.next !== null, agents.loading.value, () =>
                agents.read(true),
              ),
            ],
          ),
      ]);
  },
});
