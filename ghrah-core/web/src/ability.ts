import type { ObserverHost, ObserverSettingsPageScope } from "@ghrah/observer-web/host";
import type { PropType } from "vue";
import { Teleport, defineComponent, h, ref, watch } from "vue";
import AbilityPage from "./ability-page.ts";
import { shellStyles } from "./shell-styles.ts";

export default defineComponent({
  props: {
    host: { type: Object as PropType<ObserverHost>, required: true },
    scope: Object as PropType<ObserverSettingsPageScope>,
  },
  setup(props) {
    const open = ref(false);
    const pending = ref(false);
    const dialog = ref<HTMLDialogElement | null>(null);
    const localScope: ObserverSettingsPageScope = {
      setDirty() {},
      setPending(value) { pending.value = value; },
    };
    watch([open, dialog], ([visible, node]) => {
      if (visible && node && !node.open) node.showModal();
      if (!visible && node?.open) node.close();
    }, { flush: "post" });

    function close() {
      if (!pending.value) open.value = false;
    }

    return () => props.scope ? h(AbilityPage, { host: props.host, scope: props.scope }) : [
      h("style", shellStyles),
      h("button", {
        type: "button", class: "core-ability-entry", "aria-haspopup": "dialog",
        onClick: () => { open.value = true; },
      }, "能力管理"),
      h(Teleport, { to: "body" }, [h("dialog", {
        ref: dialog, class: "core-ability-overlay", "aria-label": "能力管理",
        onCancel: (event: Event) => { event.preventDefault(); close(); },
      }, [
        h("header", { class: "ability-header" }, [
          h("h1", "能力管理"),
          h("button", { type: "button", autofocus: true, disabled: pending.value, onClick: close }, "关闭能力管理"),
        ]),
        open.value && h(AbilityPage, { host: props.host, scope: localScope }),
      ])]),
    ];
  },
});
