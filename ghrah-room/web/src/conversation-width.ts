// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
// SPDX-License-Identifier: Apache-2.0

import type { Ref } from "vue";
import { h, onMounted, onUnmounted, ref } from "vue";

const KEY = "ghrah.workspace.conversation-width";
const DEFAULT_WIDTH = 56;
const MIN_WIDTH = 48;
const MAX_WIDTH = 88;
const STEP = 2;
const GUTTER = 3;

function clamp(value: number, max: number) {
  return Math.min(max, Math.max(MIN_WIDTH, value));
}

function savedWidth() {
  try {
    const saved = localStorage.getItem(KEY)?.trim();
    const value = saved ? Number(saved) : NaN;
    if (Number.isFinite(value)) return clamp(value, MAX_WIDTH);
  } catch {
    // 浏览器禁用存储时使用默认布局。
  }
  return DEFAULT_WIDTH;
}

export function useConversationWidth(
  flow: Ref<HTMLElement | null>,
  resize: (change: () => void) => void,
) {
  const committed = ref(savedWidth());
  const preview = ref<number | null>(null);
  const maximum = ref(MIN_WIDTH);
  let observer: ResizeObserver | undefined;
  let rootFont = 16;
  let drag: { side: "left" | "right"; pointer: number; x: number; width: number } | undefined;

  function measure() {
    if (!flow.value) return;
    const size = Number.parseFloat(getComputedStyle(document.documentElement).fontSize);
    if (size > 0) rootFont = size;
    maximum.value = Math.min(MAX_WIDTH, flow.value.clientWidth / rootFont - GUTTER);
  }

  function commit(value: number, max = maximum.value) {
    resize(() => {
      preview.value = null;
      committed.value = clamp(value, max);
    });
    try {
      localStorage.setItem(KEY, String(committed.value));
    } catch {
      // 当前窗口仍可调节宽度。
    }
  }

  onMounted(() => {
    measure();
    if (typeof ResizeObserver === "function" && flow.value) {
      observer = new ResizeObserver(measure);
      observer.observe(flow.value);
    }
  });
  onUnmounted(() => observer?.disconnect());

  function handle(side: "left" | "right", id: string) {
    if (maximum.value <= MIN_WIDTH) return null;
    const direction = side === "right" ? 1 : -1;
    const width = clamp(preview.value ?? committed.value, maximum.value);
    return h("div", {
      class: ["project-room-width-handle", `project-room-width-${side}`],
      role: "separator", tabindex: 0, "aria-orientation": "vertical", "aria-controls": id,
      "aria-label": side === "left" ? "从左侧调节消息列宽度" : "从右侧调节消息列宽度",
      "aria-valuemin": MIN_WIDTH, "aria-valuemax": Math.floor(maximum.value), "aria-valuenow": Math.floor(width),
      "data-dragging": preview.value !== null && drag?.side === side ? "" : undefined,
      title: "拖动或使用方向键调宽，双击恢复默认宽度",
      onPointerdown: (event: PointerEvent) => {
        if (event.button !== 0 || drag) return;
        const target = event.currentTarget as HTMLElement;
        target.focus();
        target.setPointerCapture(event.pointerId);
        drag = { side, pointer: event.pointerId, x: event.clientX, width };
        event.preventDefault();
      },
      onPointermove: (event: PointerEvent) => {
        if (drag?.side !== side || drag.pointer !== event.pointerId) return;
        const next = clamp(drag.width + direction * 2 * (event.clientX - drag.x) / rootFont, maximum.value);
        resize(() => { preview.value = next; });
      },
      onPointerup: (event: PointerEvent) => {
        if (drag?.side !== side || drag.pointer !== event.pointerId) return;
        drag = undefined;
        if (preview.value !== null) commit(preview.value);
      },
      onLostpointercapture: (event: PointerEvent) => {
        if (drag?.side !== side || drag.pointer !== event.pointerId) return;
        drag = undefined;
        resize(() => { preview.value = null; });
      },
      onDblclick: () => commit(DEFAULT_WIDTH, MAX_WIDTH),
      onKeydown: (event: KeyboardEvent) => {
        const widths: Partial<Record<string, number>> = {
          ArrowLeft: width - STEP * direction, ArrowRight: width + STEP * direction,
          Home: MIN_WIDTH, End: maximum.value,
        };
        const next = widths[event.key];
        if (next === undefined) return;
        event.preventDefault();
        commit(next);
      },
    });
  }

  return { width: () => preview.value ?? committed.value, handle };
}
