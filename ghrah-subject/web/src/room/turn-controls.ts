import type { PropType } from "vue";
import { defineComponent, h, shallowRef } from "vue";
import type { ManagementApi } from "../api.ts";
import { notice, useCommands } from "../controls.ts";
import { CardConfirmation } from "./card/controls.ts";
import type { TurnControlTarget } from "./turn-data.ts";

export const turnControlErrors: Readonly<Record<string, string>> = {
  BRANCH_HEAD_CONFLICT: "分支头已改变，暂时无法继续",
  CHECKPOINT_UNAVAILABLE: "轮次检查点无法读取",
  CONVERSATION_UNAVAILABLE: "当前对话权限已失效",
  MODEL_CONFIGURATION_UNAVAILABLE: "原模型配置不可用",
  ROOM_READ_ONLY: "原 Room 的成员授权已失效",
  TURN_ADMISSION_UNAVAILABLE: "暂时无法核对继续权限",
};

export const TurnControls = defineComponent({
  props: {
    api: { type: Object as PropType<ManagementApi>, required: true },
    projectId: { type: String, required: true },
    target: { type: Object as PropType<TurnControlTarget>, required: true },
    refresh: { type: Function as PropType<() => Promise<void>>, required: true },
    receipt: { type: Function as PropType<(value: unknown) => void> },
    abortOnly: Boolean,
  },
  setup(props) {
    const command = useCommands(props.api, () => props.refresh());
    const confirmation = shallowRef<TurnControlTarget>();
    let abortButton: HTMLButtonElement | undefined;

    function run(target: TurnControlTarget, action: "pause" | "resume" | "abort", mode?: "soft" | "hard") {
      const { agent_id, session_id, branch_id, turn_id, delivery_id, instance_id, generation } = target;
      void command.run("project-agent-turn-" + action, {
        project_id: props.projectId, agent_id, session_id, branch_id, turn_id, delivery_id,
        instance_id, generation, ...(mode ? { mode } : {}),
      }, props.receipt, true);
    }

    function button(label: string, action: "pause" | "resume", mode?: "soft" | "hard") {
      return h("button", {
        type: "button", disabled: command.busy.value,
        onClick: () => run(props.target, action, mode),
      }, label);
    }
    return () => {
      const { state, pause_mode } = props.target;
      const executing = state === "processing" || state === "pausing";
      const held = state === "paused" || state === "resume_queued";
      const target = confirmation.value;
      if (!executing && !held && !command.error.value && !target) return null;
      return h("div", { class: "project-agent-actions", "aria-label": "轮次控制" }, [
        !props.abortOnly && state === "processing" && button("软暂停", "pause", "soft"),
        !props.abortOnly && executing && pause_mode !== "hard" && button("硬暂停", "pause", "hard"),
        !props.abortOnly && state === "paused" && props.target.error !== "WAITING_HUMAN_INPUT"
          && button("继续轮次", "resume"),
        (executing || held) && h("button", {
          type: "button", disabled: command.busy.value,
          onClick: (event: MouseEvent) => {
            if (event.currentTarget instanceof HTMLButtonElement) abortButton = event.currentTarget;
            confirmation.value = props.target;
          },
        }, "中止轮次"),
        target && h(CardConfirmation, {
          title: "中止轮次", message: "该轮次将结束并释放分支队首。", label: "确认中止", cancel: "取消", danger: true,
          onCancel: () => {
            confirmation.value = undefined;
            abortButton?.focus();
          },
          onConfirm: () => {
            confirmation.value = undefined;
            run(target, "abort");
          },
        }),
        notice(command.error.value),
      ]);
    };
  },
});
