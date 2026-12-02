import { defineComponent, h, ref } from "vue";

export default defineComponent({
  inheritAttrs: false,
  setup(_props, { slots }) {
    const open = ref(false);
    return () => slots.ability && h("div", { class: "subject-instance-entry" }, [
      h("button", {
        type: "button", class: "project-navigation-row",
        "aria-expanded": open.value,
        onClick: () => { open.value = !open.value; },
      }, [
        h("span", { class: "project-navigation-mark", "aria-hidden": "true" }, "⚙"),
        "实例管理",
      ]),
      open.value && slots.ability(),
    ]);
  },
});
