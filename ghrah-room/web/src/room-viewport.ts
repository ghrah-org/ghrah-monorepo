import type { Ref } from "vue";
import { nextTick, onMounted, onUnmounted } from "vue";

export interface ViewportPosition {
  readonly bottom: boolean;
  readonly turnId?: string;
  readonly offset: number;
  readonly scrollTop: number;
}

export function useRoomViewport(history: Ref<HTMLElement | null>) {
  let height = 0;
  let remembered: ViewportPosition;
  let observer: ResizeObserver | undefined;

  function position(): ViewportPosition {
    const scroller = history.value;
    const scrollTop = scroller?.scrollTop ?? 0;
    if (!scroller || scroller.scrollHeight - scrollTop - scroller.clientHeight < 48) {
      return { bottom: true, offset: 0, scrollTop };
    }
    const top = scroller.getBoundingClientRect().top;
    for (const row of scroller.querySelectorAll<HTMLElement>("[data-room-turn]")) {
      const bounds = row.getBoundingClientRect();
      if (bounds.bottom > top) {
        return { bottom: false, turnId: row.dataset.roomTurn, offset: bounds.top - top, scrollTop };
      }
    }
    return { bottom: false, offset: 0, scrollTop };
  }

  function restore(saved: ViewportPosition) {
    const scroller = history.value;
    if (!scroller) return;
    const row = !saved.bottom && saved.turnId && scroller.querySelector<HTMLElement>(
      `[data-room-turn="${CSS.escape(saved.turnId)}"]`,
    );
    if (saved.bottom) scroller.scrollTop = scroller.scrollHeight;
    else if (row) {
      scroller.scrollTop += row.getBoundingClientRect().top - scroller.getBoundingClientRect().top - saved.offset;
    } else scroller.scrollTop = saved.scrollTop;
    height = scroller.clientHeight;
    remembered = position();
  }

  function onScroll() {
    // 高度变化引起的滚动先交给 ResizeObserver，以便沿用变化前的锚点。
    if (history.value?.clientHeight === height) remembered = position();
  }

  function resize(change: () => void) {
    const saved = position();
    change();
    void nextTick(() => restore(saved));
  }

  onMounted(() => {
    const scroller = history.value;
    if (!scroller) return;
    height = scroller.clientHeight;
    remembered = position();
    if (typeof ResizeObserver === "function") {
      observer = new ResizeObserver(() => {
        if (scroller.clientHeight !== height) restore(remembered);
      });
      observer.observe(scroller);
    }
  });
  onUnmounted(() => observer?.disconnect());

  return { position, restore, onScroll, resize };
}
