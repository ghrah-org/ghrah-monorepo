import { computed, nextTick, reactive, readonly, ref, watch } from "vue";
import type { Ref } from "vue";
import { preferences } from "./protocol.ts";

interface Layout {
  id: string;
  minimized: boolean;
  maximized: boolean;
  z: number;
  left: number;
  top: number;
  width: number;
  height: number;
}

export type Frame = Readonly<Layout>;

export interface WindowRef { readonly entry: string; readonly id: string }

export function useWindows(windows: Readonly<Ref<readonly WindowRef[]>>) {
  const frames = reactive(new Map<string, Layout>());
  const stage = ref<HTMLElement>();
  let layer = 0;
  const front = computed(() => Array.from(frames.values()).filter(f => !f.minimized)
    .sort((a, b) => b.z - a.z)[0]);

  function focus(frame: Frame) {
    if (front.value?.id !== frame.id) return;
    const element = stage.value?.querySelector<HTMLElement>('[data-window="' + frame.id + '"]');
    if (element && !element.contains(document.activeElement)) element.focus({ preventScroll: true });
  }
  watch(front, frame => { if (frame) void nextTick(() => focus(frame)); });

  function raise(id: string) {
    const frame = frames.get(id);
    if (!frame) return;
    frame.minimized = false;
    if (front.value?.id !== id) frame.z = ++layer;
  }
  function minimize(id: string) {
    const frame = frames.get(id);
    if (frame) frame.minimized = true;
  }
  function maximize(id: string) {
    const frame = frames.get(id);
    if (frame) frame.maximized = !frame.maximized;
  }
  function gesture(event: PointerEvent, id: string, resize = false) {
    const frame = frames.get(id);
    if (frame) capture(event, frame, resize);
  }
  watch(windows, list => {
    const ids = new Set(list.map(win => win.id));
    for (const id of frames.keys()) if (!ids.has(id)) frames.delete(id);
    for (const { id, entry } of list) {
      if (frames.has(id)) continue;
      const w = stage.value?.clientWidth ?? window.innerWidth;
      const h = stage.value?.clientHeight ?? window.innerHeight;
      const compact = entry === preferences;
      const width = Math.min(compact ? 520 : 1180, w * 0.92);
      const height = Math.min(compact ? 390 : 860, h * 0.92);
      const offset = (frames.size % 4) * 18;
      frames.set(id, {
        id, minimized: false, maximized: false, z: ++layer, width, height,
        left: Math.min((w - width) / 2 + offset, w - width),
        top: Math.min((h - height) / 2 + offset, h - height),
      });
    }
  }, { immediate: true });

  const visible = readonly(frames);
  return { lookup: (id: string) => visible.get(id), stage, front: computed(() => front.value?.id),
    raise, focus, minimize, maximize, gesture };
}

export function geometry(frame: Frame) {
  const { width, height, top, left, z } = frame;
  if (frame.maximized) return { zIndex: z };
  return {
    zIndex: z, width: width + "px", height: height + "px",
    left: "clamp(0px, " + left + "px, 100% - " + width + "px)",
    top: "clamp(0px, " + top + "px, 100% - " + height + "px)",
  };
}

/** 使用指针捕获，移出标题栏或窗口卸载时不会遗留全局拖动监听。 */
function capture(event: PointerEvent, frame: Layout, resize: boolean) {
  if (event.button !== 0 || frame.maximized || (event.target as Element).closest("button")) return;
  const handle = event.currentTarget as HTMLElement;
  const box = handle.parentElement!;
  const stage = box.parentElement!;
  const { offsetLeft: left, offsetTop: top, offsetWidth: width, offsetHeight: height } = box;
  handle.setPointerCapture(event.pointerId);
  handle.onpointermove = move => {
    if (move.pointerId !== event.pointerId) return;
    const dx = move.clientX - event.clientX;
    const dy = move.clientY - event.clientY;
    if (resize) {
      frame.width = Math.min(stage.clientWidth - left, Math.max(360, width + dx));
      frame.height = Math.min(stage.clientHeight - top, Math.max(220, height + dy));
    } else {
      frame.left = Math.max(0, Math.min(stage.clientWidth - width, left + dx));
      frame.top = Math.max(0, Math.min(stage.clientHeight - height, top + dy));
    }
  };
  handle.onlostpointercapture = () => { handle.onpointermove = null; };
}
