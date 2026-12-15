import { h, type VNode } from "vue";
import { icon } from "./art.ts";
import { badge } from "./badge.ts";
import type { Entry } from "./entries.ts";
import { t } from "./locale.ts";
import { geometry, type Frame, type useWindows } from "./windows.ts";

type Windows = ReturnType<typeof useWindows>;

function titlebar(item: Entry, frame: Frame, wm: Windows, close: (id: string) => void, writable: boolean) {
  const maximize = () => wm.maximize(frame.id);
  const label = frame.maximized ? t.restore : t.maximize;
  return h("header", {
    key: frame.id, class: "obs-title",
    onPointerdown: (event: PointerEvent) => wm.gesture(event, frame.id),
    onDblclick: (e: MouseEvent) => { if (!(e.target as Element).closest("button")) maximize(); },
  }, [
    badge(item), h("strong", item.title),
    h("button", { "aria-label": t.minimize, title: t.minimize, onClick: () => wm.minimize(frame.id) },
      [icon("minimize")]),
    h("button", { "aria-label": label, title: label, onClick: maximize },
      [icon(frame.maximized ? "restore" : "maximize")]),
    h("button", { "aria-label": t.closeWindow, title: t.keep, disabled: !writable, onClick: () => close(frame.id) },
      [icon("close")]),
  ]);
}

/** 以应用实例为视图的创建位置。窗口撤销时移除输入与外框，保留应用内容。 */
export function application(item: Entry, content: VNode | null, wm: Windows,
  close: (id: string) => void, writable: boolean) {
  const { frame } = item;
  const hidden = !frame || frame.minimized;
  return h("section", {
    key: item.app!.id, class: ["obs-window", { maximized: frame?.maximized, front: frame && frame.id === wm.front.value }],
    "aria-label": item.title, hidden, inert: hidden, tabindex: -1,
    style: frame && geometry(frame), "data-window": frame?.id,
    onPointerdownCapture: () => { if (frame) wm.raise(frame.id); },
    onFocusin: () => { if (frame && !hidden) wm.raise(frame.id); },
  }, [
    frame && titlebar(item, frame, wm, close, writable),
    h("div", { key: "content", class: "obs-content" }, [content]),
    frame && !frame.maximized && h("div", { class: "obs-grip",
      onPointerdown: (event: PointerEvent) => wm.gesture(event, frame.id, true) }),
  ]);
}
