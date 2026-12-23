import type { PropType } from "vue";
import { defineComponent, h, shallowRef } from "vue";
import type { ManagementApi } from "../api.ts";
import { notice, useCommands } from "../controls.ts";
import { CardConfirmation, cardButton } from "./card/controls.ts";
import { sameExecution, type TurnControlTarget } from "./turn-data.ts";

export const turnControlErrors: Readonly<Record<string, string>> = {
  BRANCH_HEAD_CONFLICT: "分支头已改变，暂时无法继续",
  CHECKPOINT_UNAVAILABLE: "轮次检查点无法读取",
  CONVERSATION_UNAVAILABLE: "当前对话权限已失效",
  MODEL_CONFIGURATION_UNAVAILABLE: "原模型配置不可用",
  TURN_ENDED: "指定轮次已结束，资料未送达",
  ROOM_READ_ONLY: "原 Room 的成员授权已失效",
  TURN_ADMISSION_UNAVAILABLE: "暂时无法核对继续权限",
};

export const TurnControls = defineComponent({
  props: {
    api: { type: Object as PropType<ManagementApi>, required: true },
    projectId: { type: String, required: true },
    target: { type: Object as PropType<TurnControlTarget>, required: true },
    surface: { type: String as PropType<"room" | "management">, required: true },
    refresh: { type: Function as PropType<() => Promise<void>>, required: true },
    receipt: { type: Function as PropType<(value: unknown) => void> },
    abortOnly: Boolean,
  },
  setup(props) {
    const command = useCommands(props.api, () => props.refresh());
    const confirmation = shallowRef<TurnControlTarget>();
    let abortButton: HTMLButtonElement | undefined;

    function run(target: TurnControlTarget, action: "pause" | "resume" | "abort", mode?: "soft" | "hard") {
      if (!sameExecution(target, props.target)) return;
      const { agent_id, room_id, branch_id, turn_id, delivery_id, instance_id, generation } = target;
      const address: Record<string, string> = room_id ? { room_id } : {};
      void command.run("project-agent-turn-" + action, {
        project_id: props.projectId, agent_id, ...address, branch_id, turn_id, delivery_id,
        instance_id, generation, ...(mode ? { mode } : {}),
      }, props.receipt, true);
    }

    function button(
      label: string, variant: Parameters<typeof cardButton>[1],
      action: "pause" | "resume", mode?: "soft" | "hard", title?: string,
    ) {
      return cardButton(label, variant, {
        title, disabled: command.busy.value,
        onClick: () => run(props.target, action, mode),
      }, false);
    }
    return () => {
      const { state, pause_mode } = props.target;
      const executing = state === "processing" || state === "pausing";
      const waiting = props.target.error === "WAITING_HUMAN_INPUT";
      const held = state === "paused" || state === "resume_queued";
      const target = confirmation.value && sameExecution(confirmation.value, props.target)
        ? confirmation.value : undefined;
      if (!executing && !held && !command.error.value && !target) return null;

      if (props.surface === "room") {
        const label = held ? "继续" : "暂停";
        return h("div", { class: "project-room-turn-controls", role: "group", "aria-label": "轮次控制" }, [
          (executing || held) && !waiting && cardButton(h("span", {
            class: held ? "turn-icon-play" : "turn-icon-pause",
            "aria-hidden": "true",
          }), "secondary", {
            class: "project-room-turn-button",
            "aria-label": label, title: label,
            disabled: command.busy.value || state === "pausing" || state === "resume_queued",
            onClick: () => held ? run(props.target, "resume") : run(props.target, "pause", "soft"),
          }, false),
          notice(command.error.value),
        ]);
      }

      return h("div", {
        class: "project-agent-actions", role: "group", "aria-label": "轮次控制",
      }, [
        !props.abortOnly && state === "processing" &&
          button("暂停", "secondary", "pause", "soft", "当前步骤结束后暂停"),
        !props.abortOnly && executing && pause_mode !== "hard" &&
          button("停止", "danger", "pause", "hard", "立即停止当前执行，之后可以继续"),
        !props.abortOnly && state === "paused" && !waiting && button("继续轮次", "primary", "resume"),
        (executing || held) && cardButton("中止轮次", "danger", {
          disabled: command.busy.value, "aria-haspopup": "dialog",
          onClick: (event: MouseEvent) => {
            if (event.currentTarget instanceof HTMLButtonElement) abortButton = event.currentTarget;
            confirmation.value = props.target;
          },
        }, false),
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
