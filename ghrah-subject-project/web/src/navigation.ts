import type { ObserverHost } from "@ghrah/observer-web/host";
import type { PropType } from "vue";
import { defineComponent, h, renderSlot } from "vue";
import type { ProjectNavigationScope } from "./api.ts";
import Instance from "./instance.ts";
import { projectNavigation } from "./project-navigation.ts";

export default defineComponent({
  inheritAttrs: false,
  props: {
    scope: { type: Object as PropType<ProjectNavigationScope>, required: true },
    host: { type: Object as PropType<ObserverHost>, required: true },
  },
  setup(props, { slots }) {
    return () => {
      const { project, view, selectView, profileTarget } = props.scope;
      const scope = { target: profileTarget };
      return h("div", { class: "subject-navigation-contents" }, [
        project && projectNavigation(project.name, view, selectView, project.agent_management),
        renderSlot(slots, "instance", scope, () => [h(Instance, { host: props.host, scope })]),
      ]);
    };
  },
});
