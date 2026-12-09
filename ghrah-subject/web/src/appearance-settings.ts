import type { ObserverRequestError, ObserverSettingsPageScope } from "@ghrah/observer-web/host";
import type { PropType } from "vue";
import { computed, defineComponent, h, onBeforeUnmount, ref, shallowRef, watch } from "vue";
import type { AppearanceScope, AppearanceValues, ColorMode, TextScale } from "./appearance.ts";
import { previewBackground, textScales } from "./appearance.ts";
import { appearanceStyles } from "./appearance-styles.ts";

const modes: Readonly<Record<ColorMode, string>> = {
  system: "跟随系统", light: "浅色", dark: "深色",
};

export const AppearanceSettingsPage = defineComponent({
  props: {
    appearance: { type: Object as PropType<AppearanceScope>, required: true },
    guard: { type: Object as PropType<ObserverSettingsPageScope>, required: true },
  },
  setup({ appearance, guard }) {
    const values = shallowRef<AppearanceValues>();
    const selected = shallowRef<{ file: File; url: string }>();
    const removeImage = ref(false);
    const checking = ref(false);
    const saving = ref(false);
    const progress = ref<number>();
    const error = ref("");
    const message = ref("");
    const request = new AbortController();
    let revision = 0;
    let staged: string | undefined;

    const dirty = computed(() => {
      const saved = appearance.saved.value;
      const current = values.value;
      return Boolean(current && saved && (
        selected.value || removeImage.value && saved.image
        || saved.mode !== current.mode || saved.text_scale !== current.text_scale
        || saved.transparency !== current.transparency
      ));
    });
    const pending = computed(() => checking.value || saving.value);

    function releaseImage() {
      if (selected.value) URL.revokeObjectURL(selected.value.url);
      selected.value = undefined;
      if (staged) void appearance.discard(staged);
      staged = undefined;
    }

    function reset() {
      releaseImage();
      const saved = appearance.saved.value;
      if (!saved) return;
      const { mode, text_scale, transparency } = saved;
      revision = saved.revision;
      values.value = { mode, text_scale, transparency };
      removeImage.value = false;
      error.value = "";
      message.value = "";
    }

    watch(appearance.saved, (saved) => { if (saved && !values.value) reset(); }, { immediate: true });
    watch(dirty, (value) => guard.setDirty(value), { immediate: true, flush: "sync" });
    watch(pending, (value) => guard.setPending(value), { immediate: true, flush: "sync" });
    watch([values, selected, removeImage, dirty], ([value, image, remove, changed]) => {
      appearance.preview(changed && value
        ? { ...value, imageUrl: remove ? null : image?.url }
        : undefined);
    });

    onBeforeUnmount(() => {
      request.abort();
      appearance.preview();
      releaseImage();
      guard.setDirty(false);
      guard.setPending(false);
    });

    function edit(change: Partial<AppearanceValues>) {
      if (values.value) values.value = { ...values.value, ...change };
      message.value = "";
    }

    async function choose(event: Event) {
      const input = event.currentTarget as HTMLInputElement;
      const file = input.files?.[0];
      input.value = "";
      if (!file || pending.value) return;
      checking.value = true;
      error.value = "";
      message.value = "";
      try {
        const url = await previewBackground(file);
        if (request.signal.aborted) URL.revokeObjectURL(url);
        else {
          releaseImage();
          selected.value = { file, url };
          removeImage.value = false;
        }
      } catch (reason) {
        if (!request.signal.aborted) error.value = reason instanceof Error ? reason.message : "无法打开背景图。";
      } finally {
        checking.value = false;
      }
    }

    function remove() {
      releaseImage();
      removeImage.value = true;
      error.value = "";
      message.value = "";
    }

    async function save() {
      if (!values.value || !dirty.value || pending.value) return;
      saving.value = true;
      error.value = "";
      message.value = "";
      try {
        const image = selected.value;
        if (image && !staged) {
          progress.value = 0;
          const id = await appearance.upload(image.file, request.signal, (ratio) => { progress.value = ratio; });
          if (request.signal.aborted) {
            void appearance.discard(id);
            return;
          }
          staged = id;
        }
        progress.value = undefined;
        const result = await appearance.save(
          values.value, revision, removeImage.value ? null : staged, image?.file, request.signal,
        );
        if (request.signal.aborted) return;
        if (result.conflict) {
          revision = result.appearance.revision;
          error.value = "外观已在另一处保存。请确认当前预览后再次保存，或取消以采用已保存的设置。";
        } else {
          staged = undefined;
          reset();
          message.value = "外观已保存。";
        }
      } catch (reason) {
        if (request.signal.aborted) return;
        const code = (reason as ObserverRequestError | null)?.code;
        if (code === "NOT_FOUND") staged = undefined;
        error.value = code === "INVALID_PACKAGE" ? "背景图格式无效，请重新选择。"
          : code === "TOO_LARGE" ? "背景图超出 8 MiB 或 1600 万像素。"
          : code === "NOT_FOUND" ? "背景图暂存已失效，请再次保存以重新上传。"
          : "无法保存外观，请重试。";
      } finally {
        progress.value = undefined;
        saving.value = false;
      }
    }

    return () => {
      const current = values.value;
      if (!current) return appearance.error.value ? h("div", [
        h("p", { role: "alert" }, appearance.error.value),
        h("button", { type: "button", onClick: appearance.load }, "重试"),
      ]) : h("p", { role: "status" }, "正在读取实例外观…");
      const filename = removeImage.value ? null : selected.value?.file.name ?? appearance.saved.value?.image?.filename;
      const url = appearance.view.value.imageUrl;
      return h("form", {
        class: "instance-appearance", "aria-label": "外观设置",
        onSubmit: (event: SubmitEvent) => { event.preventDefault(); void save(); },
      }, [
        h("style", appearanceStyles),
        h("fieldset", { disabled: pending.value }, [
          h("legend", "主题与文字"),
          h("label", ["明暗模式", h("select", {
            value: current.mode,
            onChange: (event: Event) => edit({ mode: (event.target as HTMLSelectElement).value as ColorMode }),
          }, Object.entries(modes).map(([value, label]) => h("option", { value }, label)))]),
          h("label", ["文字大小", h("select", {
            value: current.text_scale,
            onChange: (event: Event) => edit({ text_scale: Number((event.target as HTMLSelectElement).value) as TextScale }),
          }, textScales.map((value) => h("option", { value }, `${value}%`)))]),
        ]),
        h("fieldset", { disabled: pending.value }, [
          h("legend", "主背景图"),
          url && h("div", { class: "appearance-preview" }, [
            h("img", { src: url, alt: "主背景图预览", style: { opacity: 1 - current.transparency / 100 } }),
          ]),
          h("p", filename ?? "使用工作区画布底色"),
          h("input", {
            type: "file", accept: ".png,.jpg,.jpeg,.webp,image/png,image/jpeg,image/webp",
            "aria-label": "选择主背景图", onChange: choose,
          }),
          filename && h("button", { type: "button", onClick: remove }, "移除背景图"),
          h("label", [
            h("span", ["背景图透明度 ", h("output", `${current.transparency}%`)]),
            h("input", {
              type: "range", min: 0, max: 100, value: current.transparency, disabled: !filename,
              "aria-label": "背景图透明度",
              "aria-valuetext": `${current.transparency}%`,
              onInput: (event: Event) => edit({ transparency: (event.target as HTMLInputElement).valueAsNumber }),
            }),
          ]),
          h("p", { class: "appearance-hint" }, "0% 显示原图，100% 显示画布底色。"),
        ]),
        error.value && h("p", { role: "alert" }, error.value),
        !selected.value && !removeImage.value && appearance.imageError.value
          && h("p", { role: "status" }, appearance.imageError.value),
        checking.value && h("p", { role: "status" }, "正在检查背景图…"),
        saving.value && h("p", { role: "status" },
          progress.value === undefined ? "正在保存外观…" : `正在上传背景图 ${Math.round(progress.value * 100)}%`),
        message.value && h("p", { role: "status" }, message.value),
        h("div", { class: "appearance-actions" }, [
          h("button", { type: "button", disabled: pending.value || !dirty.value, onClick: reset }, "取消更改"),
          h("button", { type: "submit", disabled: pending.value || !dirty.value }, "保存外观"),
        ]),
      ]);
    };
  },
});
