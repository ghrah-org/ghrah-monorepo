import type { ObserverHost } from "@ghrah/observer-web/host";
import type { PropType } from "vue";
import { defineComponent, h, onBeforeUnmount, onMounted, ref, shallowRef } from "vue";

function importError(error: unknown): string {
  const code = error instanceof Error && "code" in error ? error.code : undefined;
  switch (code) {
    case "TOO_LARGE": return "压缩包超过上传大小上限。";
    case "UNSUPPORTED_ARCHIVE": return "请选择有效的 ZIP 压缩包。";
    case "INVALID_ARGUMENT": return "上传内容无效，请重新选择文件。";
    case "INVALID_PACKAGE": return "压缩包内容或能力包定义无效。";
    case "CONFLICT": return "已有同名同版本的能力包，或包身份已保留。";
    case "MCP_UNAVAILABLE": return "无法读取 MCP 服务的工具，请检查 Core 中的服务配置。";
    case "MCP_CONFIG_CHANGED": return "MCP 连接或凭据已变化，请先重新加载能力包，再重试导入。";
    case "MCP_UNSUPPORTED_TRANSPORT": return "Core 仅支持 Streamable HTTP MCP 服务。";
    case "MCP_UNSUPPORTED_AUTH": return "Core 尚未接入 MCP 外部凭据。";
    case "BUSY": return "已有导入正在进行，请稍后重试。";
    case "STORAGE_UNAVAILABLE": return "安装存储暂时不可用，请刷新目录确认结果。";
    default: return "导入失败，请检查连接后重试。";
  }
}

export default defineComponent({
  props: {
    host: { type: Object as PropType<ObserverHost>, required: true },
    limit: { type: Number, required: true },
  },
  emits: {
    close: () => true,
    installed: (_result: unknown) => true,
  },
  setup(props, { emit }) {
    const input = ref<HTMLInputElement | null>(null);
    const pick = ref<HTMLButtonElement | null>(null);
    const file = shallowRef<File | null>(null);
    const dragging = ref(false);
    const busy = ref(false);
    const progress = ref<number | null>(null);
    const error = ref("");
    const request = new AbortController();
    const max = Math.floor(props.limit / 1024 ** 2);

    onMounted(() => pick.value?.focus());
    onBeforeUnmount(() => request.abort());

    function choose(candidate: File | undefined) {
      file.value = null;
      error.value = "";
      if (!candidate) return;
      if (!candidate.name.toLowerCase().endsWith(".zip") || candidate.size === 0) {
        error.value = "请选择有效的 ZIP 压缩包。";
      } else if (candidate.size > props.limit) {
        error.value = `压缩包不能超过 ${max} MiB。`;
      } else {
        file.value = candidate;
      }
    }

    function close() {
      if (!busy.value) emit("close");
    }

    async function install(event: Event) {
      event.preventDefault();
      if (busy.value || !file.value) return;
      progress.value = null;
      busy.value = true;
      error.value = "";
      try {
        const result = await props.host.upload("/api/core/ability/catalog-import", file.value, {
          signal: request.signal, onProgress: (ratio) => { progress.value = ratio; },
        });
        if (!request.signal.aborted) emit("installed", result);
      } catch (failure) {
        if (!request.signal.aborted) error.value = importError(failure);
      } finally {
        busy.value = false;
      }
    }

    return () => h("div", {
      class: "import-scrim",
      onClick: (event: MouseEvent) => { if (event.target === event.currentTarget) close(); },
      onKeydown: (event: KeyboardEvent) => {
        if (event.key === "Escape") {
          event.preventDefault();
          event.stopPropagation();
          close();
        }
      },
    }, [h("form", {
      class: "import-dialog", role: "dialog", "aria-modal": "true", "aria-label": "导入能力包",
      onSubmit: install,
    }, [
      h("header", { class: "import-head" }, [
        h("h3", "导入能力包"),
        h("p", { class: "import-hint" }, `选择或拖入 ZIP 压缩包，最大 ${max} MiB。`),
      ]),
      h("input", {
        ref: input, class: "import-file", type: "file", tabindex: -1,
        "aria-label": "选择能力包压缩文件", accept: ".zip,application/zip", disabled: busy.value,
        onChange: () => {
          if (input.value) {
            choose(input.value.files?.[0]);
            input.value.value = "";
          }
        },
      }),
      h("button", {
        ref: pick, type: "button", class: "import-drop", disabled: busy.value,
        "data-dragging": dragging.value, "data-busy": busy.value,
        onClick: () => input.value?.click(),
        onDragover: (event: DragEvent) => { event.preventDefault(); dragging.value = !busy.value; },
        onDragleave: () => { dragging.value = false; },
        onDrop: (event: DragEvent) => {
          event.preventDefault();
          dragging.value = false;
          if (!busy.value) choose(event.dataTransfer?.files[0]);
        },
      }, [
        h("span", { class: "import-drop-title" }, file.value?.name ?? "点击选择或拖入压缩包"),
        h("span", { class: "import-drop-sub" }, file.value
          ? `${(file.value.size / 1024).toFixed(1)} KiB` : "ZIP"),
      ]),
      error.value && h("p", { class: "import-error", role: "alert" }, error.value),
      busy.value && h("p", { class: "import-progress", role: "status" },
        progress.value === 1 ? "正在安装…" : `上传 ${Math.floor((progress.value ?? 0) * 100)}%`),
      h("div", { class: "import-actions" }, [
        h("button", { type: "button", disabled: busy.value, onClick: close }, "取消"),
        h("button", { type: "submit", disabled: busy.value || !file.value }, "导入并安装"),
      ]),
    ])]);
  },
});
