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
    addFiles: Function as PropType<(files: readonly File[]) => void>,
  },
  setup(props, { slots }) {
    const id = useId();
    const form = ref<HTMLFormElement | null>(null);
    const editor = ref<HTMLTextAreaElement | null>(null);
    const files = ref<HTMLInputElement | null>(null);
    const editing = ref(false);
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
      "data-editing": editing.value ? "" : undefined,
      onFocusout: (event: FocusEvent) => {
        if (!(event.relatedTarget instanceof Node) || !form.value?.contains(event.relatedTarget)) {
          editing.value = false;
        }
      },
      onDragover: (event: DragEvent) => {
        if (!props.readOnly && props.addFiles && event.dataTransfer?.types.includes("Files")) event.preventDefault();
      },
      onDrop: (event: DragEvent) => {
        const dropped = event.dataTransfer?.files;
        if (dropped?.length && props.addFiles) {
          event.preventDefault();
          if (!props.readOnly) props.addFiles(Array.from(dropped));
        }
      },
    }, [
      h("style", messageInputStyles),
      slots.status?.(),
      slots.attachments?.(),
      h("label", { for: id, class: "room-message-input-label" }, "消息"),
      withDirectives(h("textarea", {
        ref: editor, id, rows: 1, placeholder: "输入消息",
        disabled: props.readOnly,
        "onUpdate:modelValue": props.updateText,
        onKeydown,
        onFocus: () => { editing.value = true; },
        onPaste: (event: ClipboardEvent) => {
          if (props.readOnly || !props.addFiles || event.clipboardData?.getData("text/plain")) return;
          const images = Array.from(event.clipboardData?.files ?? []).filter((file) => file.type.startsWith("image/"));
          if (images.length) { event.preventDefault(); props.addFiles(images); }
        },
      }), [[vModelText, props.text]]),
      h("div", { class: "room-message-input-toolbar" }, [
        h("div", { class: "room-message-input-tools" }, [
          slots.tools?.(),
          props.addFiles && h("input", {
            type: "file", hidden: true, multiple: true, ref: files, "aria-label": "选择附件",
            onChange: (event: Event) => {
              const field = event.currentTarget;
              if (!(field instanceof HTMLInputElement)) return;
              if (field.files && !props.readOnly) props.addFiles?.(Array.from(field.files));
              field.value = "";
            },
          }),
          props.addFiles && h("button", {
            type: "button", disabled: props.readOnly, onClick: () => files.value?.click(),
          }, "添加附件"),
        ]),
        h("button", { type: "submit", disabled: !props.canSend }, props.sending ? "发送中" : "发送"),
      ]),
    ]);
  },
});
