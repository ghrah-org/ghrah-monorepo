import type { ObserverHost } from "@ghrah/observer-web/host";
import type { PropType } from "vue";
import { defineComponent, h, nextTick, onMounted, onUnmounted, ref, shallowRef } from "vue";
import type { Attachment } from "./attachment-data.ts";
import { readAttachment, readPart } from "./attachment-data.ts";
import type { ProjectRoomAddress } from "./composer-slot.ts";

const styles = `
.room-attachment-view { position:relative; display:grid; gap:var(--ghrah-ui-space-text-2, 0.25em); justify-items:start; min-inline-size:0; }
.room-attachment-view figure { margin:0; inline-size:fit-content; max-inline-size:100%; }
.room-attachment-view img { display:block; border-radius:var(--ghrah-ui-radius-md, 0.5rem); max-inline-size:100%; max-block-size:22rem; }
.room-attachment-view--draft img { inline-size:3rem; block-size:3rem; object-fit:cover; }
.room-attachment-view button { color:inherit; overflow-wrap:anywhere; font:inherit; cursor:pointer; }
.room-attachment-view p { margin:0; font-size:var(--ghrah-ui-font-size-caption, 0.75rem); }
.room-attachment-view [role=alert] { color:var(--color-danger); }
.room-image-menu { position:fixed; inset:auto; margin:0; padding:var(--ghrah-ui-space-text-2, 0.25em);
  border:var(--ghrah-ui-border-width, 1px) solid var(--color-border);
  border-radius:var(--ghrah-ui-radius-sm, 0.375rem); background:var(--color-surface); color:var(--color-text); }
`;

async function clipboardPng(blob: Blob): Promise<Blob> {
  if (blob.type === "image/png") return blob;
  const bitmap = await createImageBitmap(blob);
  try {
    const canvas = document.createElement("canvas");
    canvas.width = bitmap.width;
    canvas.height = bitmap.height;
    const context = canvas.getContext("2d");
    if (!context) throw new Error("无法解码图像");
    context.drawImage(bitmap, 0, 0);
    return await new Promise((resolve, reject) => canvas.toBlob(
      (result) => result ? resolve(result) : reject(new Error("无法编码图像")), "image/png",
    ));
  } finally {
    bitmap.close();
  }
}

export const AttachmentView = defineComponent({
  props: {
    host: { type: Object as PropType<ObserverHost>, required: true },
    scope: { type: Object as PropType<ProjectRoomAddress>, required: true },
    attachmentId: { type: String, required: true },
    image: Boolean,
    draft: Boolean,
    metadata: Object as PropType<Attachment>,
  },
  setup(props) {
    const metadata = shallowRef(props.metadata);
    const blob = shallowRef<Blob>();
    const url = ref("");
    const status = ref("");
    const error = ref("");
    const menu = ref<HTMLDivElement | null>(null);
    const copyButton = ref<HTMLButtonElement | null>(null);
    const anchor = ref<HTMLElement | null>(null);
    const loading = ref(false);
    const fallback = ref(false);
    const lifetime = new AbortController();
    let first: Awaited<ReturnType<typeof readPart>> | undefined;

    async function load() {
      if (loading.value) return;
      loading.value = true;
      error.value = "";
      try {
        if (!props.metadata || props.image) {
          first = await readPart(props.host, props.scope, props.attachmentId, 0, lifetime.signal);
          if (lifetime.signal.aborted) return;
          metadata.value = first;
          if (props.image) blob.value = await readAttachment(
            props.host, props.scope, props.attachmentId, lifetime.signal, first,
          );
        }
        if (blob.value && !lifetime.signal.aborted) url.value = URL.createObjectURL(blob.value);
      } catch {
        if (!lifetime.signal.aborted) error.value = "无法读取附件。";
      } finally {
        loading.value = false;
      }
    }

    async function download() {
      if (loading.value || !metadata.value) return;
      loading.value = true;
      error.value = "";
      try {
        const file = await readAttachment(props.host, props.scope, props.attachmentId, lifetime.signal, first);
        if (lifetime.signal.aborted) return;
        const href = URL.createObjectURL(file);
        const link = document.createElement("a");
        link.href = href;
        link.download = metadata.value.filename;
        link.click();
        window.setTimeout(() => URL.revokeObjectURL(href), 1000);
      } catch {
        if (!lifetime.signal.aborted) error.value = "下载附件失败。";
      } finally {
        loading.value = false;
      }
    }

    function closeMenu(restoreFocus = true) {
      menu.value?.hidePopover?.();
      if (restoreFocus) anchor.value?.focus();
    }

    function closeOutside(event: PointerEvent) {
      if (menu.value?.showPopover && menu.value.matches(":popover-open") && event.target instanceof Node
          && !menu.value.contains(event.target) && !anchor.value?.contains(event.target)) closeMenu(false);
    }

    function openMenu(event: MouseEvent | KeyboardEvent) {
      if (!blob.value || !navigator.clipboard?.write || typeof ClipboardItem !== "function" || fallback.value) return;
      const popover = menu.value;
      if (!popover || typeof popover.showPopover !== "function" || !(event.currentTarget instanceof HTMLElement)) return;
      event.preventDefault();
      if (popover.matches(":popover-open")) return;
      anchor.value = event.currentTarget;
      const rect = event.currentTarget.getBoundingClientRect();
      popover.style.left = `${event instanceof MouseEvent && event.clientX || rect.left}px`;
      popover.style.top = `${event instanceof MouseEvent && event.clientY || rect.bottom}px`;
      popover.showPopover();
      const box = popover.getBoundingClientRect();
      popover.style.left = `${Math.max(0, Math.min(box.left, window.innerWidth - box.width))}px`;
      popover.style.top = `${Math.max(0, Math.min(box.top, window.innerHeight - box.height))}px`;
      void nextTick(() => copyButton.value?.focus());
    }

    async function copy() {
      if (!blob.value) return;
      closeMenu();
      error.value = "";
      status.value = "";
      try {
        await navigator.clipboard.write([new ClipboardItem({ "image/png": clipboardPng(blob.value) })]);
        status.value = "已复制图像。";
      } catch {
        fallback.value = true;
        error.value = "复制图像失败，可使用浏览器的图片菜单。";
      }
    }

    onMounted(() => {
      document.addEventListener("pointerdown", closeOutside);
      void load();
    });
    onUnmounted(() => {
      document.removeEventListener("pointerdown", closeOutside);
      lifetime.abort();
      if (url.value) URL.revokeObjectURL(url.value);
    });

    return () => h("div", { class: ["room-attachment-view", props.draft && "room-attachment-view--draft"] }, [
      h("style", styles),
      props.image && url.value ? h("figure", [
        h("img", {
          src: url.value, alt: metadata.value?.filename ?? "附件图像",
          tabindex: 0, onContextmenu: openMenu, onClick: openMenu,
          onError: () => {
            URL.revokeObjectURL(url.value);
            url.value = "";
            blob.value = undefined;
            error.value = "附件无法作为图像显示。";
          },

          onKeydown: (event: KeyboardEvent) => {
            if (event.key === "Enter" || event.key === "ContextMenu" || (event.shiftKey && event.key === "F10")) {
              openMenu(event);
            }
          },
        }),
        h("div", {
          ref: menu, popover: "manual", class: "room-image-menu",
          onKeydown: (event: KeyboardEvent) => {
            if (event.key === "Escape") { event.preventDefault(); closeMenu(); }
          },
        }, [h("button", { ref: copyButton, type: "button", onClick: copy }, "复制图像")]),
      ]) : !props.image && metadata.value ? h("button", {
        type: "button", disabled: loading.value, onClick: download,
      }, `下载 ${metadata.value.filename}`) : null,
      loading.value && !metadata.value && h("p", { role: "status" }, "正在读取附件。"),
      status.value && h("p", { role: "status" }, status.value),
      error.value && h("p", { role: "alert" }, error.value),
      error.value && (!metadata.value || props.image && !url.value) && h("button", { type: "button", onClick: load }, "重试读取"),
    ]);
  },
});
