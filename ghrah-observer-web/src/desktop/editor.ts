import { defineComponent, h, ref, watch, type PropType } from "vue";
import { t } from "./locale.ts";

/** 本地文本由本标签持有。用户点击时仅传递选区，组件不接收来源应用的宿主句柄。 */
export const TextEditor = defineComponent({
  props: {
    quote: Function as PropType<(text: string) => boolean>,
    binding: String,
    disabled: Boolean,
  },
  setup(props) {
    const input = ref<HTMLTextAreaElement>();
    const selected = ref(false);
    const notice = ref("");
    function update() {
      const el = input.value;
      selected.value = !!el && el.selectionEnd > el.selectionStart;
    }
    watch(() => props.binding, () => { notice.value = ""; update(); });
    return () => {
      const quote = props.quote;
      return h("div", { class: "obs-editor" }, [
        h("div", [
          h("strong", t.text),
          h("span", { role: "status" }, notice.value),
          quote && h("button", {
            disabled: !selected.value || props.disabled,
            onClick() {
              const el = input.value;
              if (!el) return;
              const text = el.value.slice(el.selectionStart, el.selectionEnd);
              notice.value = quote(text) ? t.inserted : t.rejected;
            },
          }, t.quote),
        ]),
        h("textarea", { ref: input, "aria-label": t.text, placeholder: t.textHint,
          onSelect: update, onInput: () => { notice.value = ""; update(); }, onKeyup: update, onPointerup: update }),
      ]);
    };
  },
});
