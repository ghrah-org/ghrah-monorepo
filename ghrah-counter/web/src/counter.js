import { h, onMounted, ref } from "/shell/vue.js";

export default {
  props: { host: { type: Object, required: true } },
  setup({ host }) {
    const value = ref(null);
    const waiting = ref(true);
    const error = ref("");
    const read = async () => {
      value.value = (await host.request("/api/counter")).value;
    };

    onMounted(async () => {
      try {
        await read();
      } catch {
        error.value = "无法读取计数。";
      } finally {
        waiting.value = false;
      }
    });

    async function increment() {
      if (waiting.value) return;
      waiting.value = true;
      error.value = "";
      try {
        value.value = (await host.request("/api/counter/increment", "POST")).value;
      } catch {
        try {
          await read();
          error.value = "无法确认增加结果。已重新读取计数。";
        } catch {
          error.value = "无法确认增加结果，当前计数暂不可用。";
          value.value = null;
        }
      } finally {
        waiting.value = false;
      }
    }

    return () =>
      h("section", { class: "surface", "aria-labelledby": "counter-title" }, [
        h("h2", { id: "counter-title" }, "计数器"),
        h("output", { "aria-label": "当前计数" }, value.value ?? "—"),
        h("button", { type: "button", disabled: waiting.value, onClick: increment }, "+1"),
        error.value && h("p", { role: "alert" }, error.value),
      ]);
  },
};
