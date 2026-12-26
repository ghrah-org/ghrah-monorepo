// SPDX-License-Identifier: Apache-2.0
import { computed, ref, shallowRef } from "vue";
import type { ObserverDocument, ObserverTextFiles } from "@ghrah/observer-web/host";
import { plainText, serializeText } from "./text.ts";

/** 一个标签一份文档。只有宿主确认写入后才能更新原文和文件授权。 */
export function useDocument(files: ObserverTextFiles) {
  const file = shallowRef<ObserverDocument>();
  const text = ref("");
  const busy = ref(false);
  const dirty = computed(() => text.value !== plainText(file.value?.raw ?? ""));
  const copy = computed(() => files.copyOnly && !file.value?.writable);
  const pending = computed(() => busy.value || dirty.value);
  let disposed = false;

  async function execute(action: "open" | "save" | "as", source?: File) {
    if (busy.value || disposed) return false;
    busy.value = true;
    try {
      const next = action === "open" ? await files.open(source)
        : await files.save(file.value, serializeText(file.value?.raw ?? "", text.value), action === "as");
      if (!next) return false;
      if (disposed) {
        files.release(next);
        return false;
      }
      if (file.value && file.value !== next) files.release(file.value);
      file.value = next;
      if (action === "open") text.value = plainText(next.raw);
      return true;
    } finally {
      busy.value = false;
    }
  }

  function dispose() {
    disposed = true;
    if (file.value) files.release(file.value);
    file.value = undefined;
  }

  return { file, text, busy, dirty, copy, pending, execute, dispose };
}
