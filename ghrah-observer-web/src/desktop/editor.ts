import { computed, defineComponent, h, onUnmounted, ref, shallowRef, watch, type PropType } from "vue";
import type { ObserverHost, ObserverDocument } from "../host-contract.ts";
import { plainText, serializeText } from "./files.ts";
import { t } from "./locale.ts";

/** 本地文本由本标签持有。用户点击时仅传递选区，组件不接收来源应用的宿主句柄。 */
export const TextEditor = defineComponent({
  props: {
    host: { type: Object as PropType<ObserverHost>, required: true },
  },
  setup(props) {
    const input = ref<HTMLTextAreaElement>();
    const picker = ref<HTMLInputElement>();
    const { host } = props;
    if (!host.files) return () => h("p", { role: "status" }, t.filesUnavailable);
    const files = host.files;
    const file = shallowRef<ObserverDocument>();
    const text = ref("");
    const original = computed(() => plainText(file.value?.raw ?? ""));
    const dirty = computed(() => text.value !== original.value);
    const busy = ref(false);
    let disposed = false;
    const selected = ref(false);
    const notice = ref("");
    const name = computed(() => file.value?.name || t.untitled);
    const copy = computed(() => files.copyOnly && !file.value?.writable);

    function preventLoss(event: BeforeUnloadEvent) {
      event.preventDefault();
      event.returnValue = true;
    }
    watch(dirty, changed => {
      if (changed) window.addEventListener("beforeunload", preventLoss);
      else window.removeEventListener("beforeunload", preventLoss);
    });
    watch([name, dirty], () => host.setTabLabel?.((dirty.value ? "• " : "") + name.value), { immediate: true });
    onUnmounted(() => {
      disposed = true;
      host.setTabLabel?.();
      files.release(file.value);
      window.removeEventListener("beforeunload", preventLoss);
    });

    async function run(action: "open" | "save" | "as", source?: File) {
      if (busy.value) return;
      const opening = action === "open";
      if (opening && !source) {
        if (dirty.value && !window.confirm(t.discardText)) return;
        if (files.inputOnly) { picker.value?.click(); return; }
      }
      busy.value = true;
      notice.value = opening ? t.reading : t.writing;
      try {
        const next = opening ? await files.open(source)
          : await files.save(file.value, serializeText(file.value?.raw ?? "", text.value), action === "as");
        if (disposed) { files.release(next); return; }
        if (!next) {
          notice.value = !opening && copy.value ? t.downloading : "";
          return;
        }
        files.release(file.value);
        file.value = next;
        if (opening) {
          text.value = original.value;
          input.value?.setSelectionRange(0, 0);
          selected.value = false;
        }
        notice.value = opening ? "" : t.saved;
      } catch (error) {
        if (error instanceof DOMException && error.name === "AbortError") notice.value = "";
        else if (error === "invalid") notice.value = t.fileInvalid;
        else if (error === "large") notice.value = t.fileLarge;
        else if (error === "changed") notice.value = t.fileChanged;
        else notice.value = opening ? t.openFailed : t.saveFailed;
      } finally {
        busy.value = false;
        input.value?.focus();
      }
    }
    function shortcut(event: KeyboardEvent) {
      if (!(event.ctrlKey || event.metaKey) || event.altKey || event.isComposing) return;
      const key = event.key.toLowerCase();
      if (key !== "s" && key !== "o") return;
      event.preventDefault();
      void run(key === "o" ? "open" : event.shiftKey ? "as" : "save");
    }
    function update() {
      const el = input.value;
      selected.value = !!el && el.selectionEnd > el.selectionStart;
    }
    watch(() => host.hosting, () => { notice.value = ""; update(); });
    return () => {
      const quote = host.quote;
      return h("div", { class: "obs-editor", onKeydown: shortcut }, [
        h("div", [
          files.inputOnly && h("input", { ref: picker, type: "file", hidden: true,
            onChange() {
              const file = picker.value?.files?.[0];
              if (file) { picker.value!.value = ""; void run("open", file); }
            } }),
          h("button", { disabled: busy.value, onClick: () => run("open") }, t.openFile),
          h("button", { disabled: busy.value, onClick: () => run("save") }, copy.value ? t.download : t.save),
          !files.copyOnly && h("button", { disabled: busy.value, onClick: () => run("as") }, t.saveAs),
          h("strong", { title: name.value }, name.value),
          h("span", { role: "status" }, notice.value || (dirty.value ? t.modified : "")),
          quote && h("button", {
            disabled: busy.value || !selected.value,
            onClick() {
              const el = input.value;
              if (!el) return;
              const text = el.value.slice(el.selectionStart, el.selectionEnd);
              notice.value = quote(text) ? t.inserted : t.rejected;
            },
          }, t.quote),
        ]),
        h("textarea", { ref: input, "aria-label": t.text, placeholder: t.textHint,
          value: text.value, readonly: busy.value, spellcheck: false,
          onSelect: update, onInput: () => { text.value = input.value!.value; notice.value = ""; update(); },
          onKeyup: update, onPointerup: update }),
      ]);
    };
  },
});
