import type { ObserverHost, ObserverUiContribution } from "@ghrah/observer-web/host";
import type { PropType } from "vue";
import { computed, defineComponent, h, onMounted, onUnmounted, ref, shallowRef } from "vue";
import { instanceDockStyles } from "./instance-dock-styles.ts";

export const instanceDockPoint = "instance.dock";

/** 生成扩展贡献在宿主内的唯一键；插槽点与条目 ID 共同定位一项贡献。 */
export function dockKey(contribution: Pick<ObserverUiContribution, "point" | "id">) {
  return `${contribution.point}:${contribution.id}`;
}

/** 订阅实例能力坞贡献，并根据发布目录的出现与撤回维护当前激活项。 */
export function useInstanceDock(host: ObserverHost) {
  const contributions = shallowRef<readonly ObserverUiContribution[]>(host.ui.contributions);
  const activeKey = ref<string | null>(null);
  let stop: (() => void) | undefined;
  let unmounted = false;

  function sync(next: readonly ObserverUiContribution[]) {
    if (unmounted) return;
    contributions.value = next;
    if (activeKey.value !== null && !next.some((item) => item.point === instanceDockPoint && dockKey(item) === activeKey.value)) {
      activeKey.value = null;
    }
  }

  onMounted(() => {
    if (unmounted) return;
    stop = host.ui.subscribe(sync);
    sync(host.ui.contributions);
  });
  onUnmounted(() => {
    unmounted = true;
    stop?.();
    stop = undefined;
  });

  const entries = computed(() => contributions.value.filter((item) => item.point === instanceDockPoint));
  const active = computed(() => activeKey.value === null ? null
    : entries.value.find((item) => dockKey(item) === activeKey.value) ?? null);

  return {
    entries,
    activeKey,
    active,
    select(contribution: ObserverUiContribution) {
      if (contribution.point === instanceDockPoint && entries.value.some((item) => dockKey(item) === dockKey(contribution))) {
        activeKey.value = dockKey(contribution);
      }
    },
    home() { activeKey.value = null; },
  };
}

/** 实例能力坞只负责入口的选择状态与可访问名称，模块页面由贡献自带的 view 渲染。 */
export const InstanceDock = defineComponent({
  inheritAttrs: false,
  props: {
    entries: { type: Array as PropType<readonly ObserverUiContribution[]>, required: true },
    activeKey: { type: String as PropType<string | null>, default: null },
  },
  emits: {
    select: (_contribution: ObserverUiContribution) => true,
  },
  setup(props, { emit }) {
    return () => [
      h("style", instanceDockStyles),
      h("nav", { class: "instance-dock", "aria-label": "实例能力" }, props.entries.map((entry) => {
        const key = dockKey(entry);
        return h("button", {
          key, type: "button", class: "instance-dock-entry", "aria-pressed": key === props.activeKey,
          title: entry.label, onClick: () => emit("select", entry),
        }, [
          h("span", { class: "instance-dock-icon", "aria-hidden": "true" }, [h(entry.icon)]),
          h("span", { class: "instance-dock-label" }, entry.label),
        ]);
      })),
    ];
  },
});
