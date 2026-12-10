import type { ObserverHost } from "@ghrah/observer-web/host";
import type { PropType } from "vue";
import { defineComponent, h, renderSlot } from "vue";
import type { ProjectNavigationScope } from "./api.ts";
import Instance from "./instance.ts";
import { RoomNavigation } from "./room-navigation.ts";

export default defineComponent({
  inheritAttrs: false,
  props: {
    scope: { type: Object as PropType<ProjectNavigationScope>, required: true },
    host: { type: Object as PropType<ObserverHost>, required: true },
  },
  setup(props, { slots }) {
    return () => {
      const scope = {
        target: props.scope.profileTarget,
        settingsTarget: props.scope.settingsTarget,
        appearance: props.scope.appearance,
      };
      return h("div", { class: "subject-navigation-contents" }, [
        h(RoomNavigation, { key: props.scope.project?.project_id, scope: props.scope }),
        renderSlot(slots, "instance", scope, () => [h(Instance, { host: props.host, scope })]),
      ]);
    };
  },
});
