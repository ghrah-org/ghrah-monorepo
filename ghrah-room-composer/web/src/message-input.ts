import {
  defineComponent, h, onMounted, onUnmounted, ref, useId, vModelText, watch, withDirectives,
} from "vue";
import type { PropType } from "vue";
import { messageInputStyles } from "./message-input-styles.ts";

export const MessageInput = defineComponent({
  props: {
    text: { type: String, required: true },
    readOnly: Boolean,
    sending: Boolean,
    canSend: Boolean,
    updateText: { type: Function as PropType<(text: string) => void>, required: true },
    send: { type: Function as PropType<() => Promise<void>>, required: true },
  },
  setup(props, { slots }) {
    const id = useId();
    const form = ref<HTMLFormElement | null>(null);
    const editor = ref<HTMLTextAreaElement | null>(null);
    let observer: ResizeObserver | undefined;
    let width = 0;

    function autosize() {
      const input = editor.value;
      if (!input) return;
      input.style.removeProperty("height");
      if (input.scrollHeight > input.clientHeight) {
        input.style.height = `${input.scrollHeight}px`;
      }
    }

    watch(() => props.text, autosize, { flush: "post" });
    onMounted(() => {
      autosize();
      if (typeof ResizeObserver === "function" && form.value) {
        observer = new ResizeObserver(([entry]) => {
          if (!entry || width === entry.contentRect.width) return;
          width = entry.contentRect.width;
          autosize();
        });
        observer.observe(form.value);
      }
    });
    onUnmounted(() => observer?.disconnect());

    function submit(event: Event) {
      event.preventDefault();
      if (props.canSend) void props.send();
    }

    function onKeydown(event: KeyboardEvent) {
      if (event.key === "Enter" && !event.shiftKey && !event.isComposing && event.keyCode !== 229) {
        submit(event);
      }
    }

    return () => h("form", {
      ref: form, class: "room-message-input", "aria-busy": props.sending, onSubmit: submit,
    }, [
      h("style", messageInputStyles),
      slots.status?.(),
      h("label", { for: id, class: "room-message-input-label" }, "消息"),
      withDirectives(h("textarea", {
        ref: editor, id, rows: 1, placeholder: "输入消息",
        disabled: props.readOnly,
        "onUpdate:modelValue": props.updateText,
        onKeydown,
      }), [[vModelText, props.text]]),
      h("div", { class: "room-message-input-toolbar" }, [
        h("div", { class: "room-message-input-tools" }, slots.tools?.()),
        h("button", { type: "submit", disabled: !props.canSend }, props.sending ? "发送中" : "发送"),
      ]),
    ]);
  },
});
