import type { ObserverHost, ObserverRequestError } from "@ghrah/observer-web/host";
import { computed, onMounted, onUnmounted, ref, shallowRef, watch } from "vue";
import { object } from "./room/attachment-data.ts";

const route = "/api/subject/appearance";
const maxBytes = 8 * 1024 * 1024;
const maxPixels = 16_000_000;
const imageTypes = ["image/png", "image/jpeg", "image/webp"];

export const textScales = [90, 100, 110, 125] as const;
export type ColorMode = "system" | "light" | "dark";
export type TextScale = (typeof textScales)[number];

export interface AppearanceValues {
  readonly mode: ColorMode;
  readonly text_scale: TextScale;
  readonly transparency: number;
}

interface Background {
  readonly image_id: string;
  readonly filename: string;
  readonly mime: string;
  readonly size: number;
}

interface Appearance extends AppearanceValues {
  readonly revision: number;
  readonly image: Background | null;
}

interface Preview extends AppearanceValues {
  readonly imageUrl?: string | null;
}

const defaults: AppearanceValues = { mode: "system", text_scale: 100, transparency: 65 };

function isId(value: unknown): value is string {
  return typeof value === "string" && /^[0-9a-f]{32}$/.test(value);
}

function bounded(value: unknown, min: number, max: number): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && min <= value && value <= max;
}

function decodeImage(value: unknown): Background {
  if (!object(value) || !isId(value.image_id) || typeof value.filename !== "string"
    || typeof value.mime !== "string" || !imageTypes.includes(value.mime)
    || !bounded(value.size, 1, maxBytes) || !bounded(value.width, 1, maxPixels)
    || !bounded(value.height, 1, maxPixels) || value.width * value.height > maxPixels) {
    throw new Error("背景图回执无效");
  }
  return { image_id: value.image_id, filename: value.filename, mime: value.mime, size: value.size };
}

function decode(value: unknown): Appearance {
  if (!object(value) || !bounded(value.revision, 0, Number.MAX_SAFE_INTEGER)
    || (value.mode !== "system" && value.mode !== "light" && value.mode !== "dark")
    || !textScales.some((scale) => scale === value.text_scale) || !bounded(value.transparency, 0, 100)) {
    throw new Error("外观设置回执无效");
  }
  return {
    revision: value.revision, mode: value.mode, text_scale: value.text_scale as TextScale,
    transparency: value.transparency, image: value.image === null ? null : decodeImage(value.image),
  };
}

async function decodedUrl(blob: Blob) {
  const url = URL.createObjectURL(blob);
  try {
    const image = new Image();
    image.src = url;
    await image.decode();
    if (!image.naturalWidth || !image.naturalHeight || image.naturalWidth * image.naturalHeight > maxPixels) {
      throw new Error("背景图不能超过 1600 万像素。");
    }
    return url;
  } catch (error) {
    URL.revokeObjectURL(url);
    if (error instanceof DOMException) throw new Error("无法解码背景图。");
    throw error;
  }
}

export async function previewBackground(file: File) {
  if (file.size === 0 || file.size > maxBytes) throw new Error("请选择不超过 8 MiB 的图片。");
  const header = new Uint8Array(await file.slice(0, 12).arrayBuffer());
  const signature = String.fromCharCode(...header);
  if (!signature.startsWith("\x89PNG\r\n\x1a\n") && !signature.startsWith("\xff\xd8\xff")
    && !(signature.startsWith("RIFF") && signature.slice(8) === "WEBP")) {
    throw new Error("请选择 PNG、JPEG 或 WebP 图片。");
  }
  return decodedUrl(file);
}

async function readBackground(host: ObserverHost, image: Background, signal: AbortSignal) {
  const bytes = new Uint8Array(image.size);
  for (let offset = 0; offset < bytes.length;) {
    const value = await host.request(`${route}/image`, "POST", {
      signal, body: { image_id: image.image_id, offset },
    });
    if (!object(value) || value.image_id !== image.image_id || value.offset !== offset
      || typeof value.data !== "string") throw new Error("背景图分块无效");
    const block = atob(value.data);
    const end = offset + block.length;
    if (!block.length || end > bytes.length || value.next_offset !== (end < bytes.length ? end : null)) {
      throw new Error("背景图读取不完整");
    }
    for (let index = 0; index < block.length; index += 1) bytes[offset + index] = block.charCodeAt(index);
    offset = end;
  }
  return decodedUrl(new Blob([bytes], { type: image.mime }));
}

export function useAppearance(host: ObserverHost) {
  const saved = shallowRef<Appearance>();
  const draft = shallowRef<Preview>();
  const imageUrl = shallowRef<string | null>(null);
  const error = ref("");
  const imageError = ref("");
  let loading: AbortController | undefined;
  let localImage: { id: string; file: File } | undefined;

  function accept(value: Appearance) {
    if (!saved.value || value.revision >= saved.value.revision) saved.value = value;
  }

  async function load() {
    loading?.abort();
    const request = new AbortController();
    loading = request;
    error.value = "";
    try {
      const value = decode(await host.request(route, "GET", { signal: request.signal }));
      if (!request.signal.aborted) accept(value);
    } catch (reason) {
      if (request.signal.aborted) return;
      const code = (reason as ObserverRequestError | null)?.code;
      error.value = code === "ROUTE_UNAVAILABLE" || code === "ACCESS_DENIED" || code === "NOT_FOUND"
        ? "当前发行版未开放实例外观设置。" : "无法读取实例外观。";
    }
  }

  watch(() => saved.value?.image?.image_id, async (id, _, onCleanup) => {
    const request = new AbortController();
    onCleanup(() => request.abort());
    imageError.value = "";
    if (imageUrl.value) URL.revokeObjectURL(imageUrl.value);
    imageUrl.value = null;
    const image = saved.value?.image;
    if (!id || !image) return;
    if (localImage?.id === id) {
      imageUrl.value = URL.createObjectURL(localImage.file);
      localImage = undefined;
      return;
    }
    try {
      const url = await readBackground(host, image, request.signal);
      if (request.signal.aborted) URL.revokeObjectURL(url);
      else imageUrl.value = url;
    } catch (reason) {
      if (request.signal.aborted) return;
      if ((reason as ObserverRequestError | null)?.code === "NOT_FOUND") await load();
      if (!request.signal.aborted && saved.value?.image?.image_id === id) {
        imageError.value = "无法读取已保存的背景图，已显示画布底色。";
      }
    }
  });

  onMounted(() => { void load(); });
  onUnmounted(() => {
    loading?.abort();
    if (imageUrl.value) URL.revokeObjectURL(imageUrl.value);
  });

  return {
    saved, error, imageError, load,
    view: computed(() => ({
      ...(draft.value ?? saved.value ?? defaults),
      imageUrl: draft.value?.imageUrl === undefined ? imageUrl.value : draft.value.imageUrl,
    })),
    preview(value?: Preview) { draft.value = value; },
    async upload(file: File, signal: AbortSignal, onProgress: (ratio: number) => void) {
      const value = await host.upload(`${route}/upload`, file, { signal, onProgress });
      if (!object(value) || !isId(value.image_id)) throw new Error("背景图上传回执无效");
      return value.image_id;
    },
    discard(id: string) {
      return host.request(`${route}/discard`, "POST", { body: { upload_id: id } }).catch(() => {});
    },
    async save(values: AppearanceValues, revision: number, imageId: string | null | undefined, file: File | undefined,
      signal: AbortSignal) {
      const result = await host.request(`${route}/save`, "POST", {
        signal,
        body: {
          ...values, expected_revision: revision,
          ...(imageId !== undefined ? { replace_image: true, image_id: imageId } : {}),
        },
      });
      if (!object(result) || typeof result.conflict !== "boolean") throw new Error("外观保存回执无效");
      const value = decode(result.appearance);
      if (file && !result.conflict && value.image) localImage = { id: value.image.image_id, file };
      accept(value);
      return { conflict: result.conflict, appearance: value };
    },
  };
}

export type AppearanceScope = ReturnType<typeof useAppearance>;
