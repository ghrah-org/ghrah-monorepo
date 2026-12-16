import { h, type VNode } from "vue";
import { icon } from "./art.ts";
import { badge } from "./badge.ts";
import type { Entry } from "./entries.ts";
import type { DesktopWindow, Operation } from "./topology.ts";
import { tabBar } from "./tabs.ts";
import { t } from "./locale.ts";
import { geometry, type Frame, type useWindows } from "./windows.ts";

type Send = (operation: Operation) => void;
type Windows = ReturnType<typeof useWindows>;

function titlebar(item: Entry, frame: Frame, wm: Windows, send: Send, writable: boolean) {
  const maximize = () => wm.maximize(frame.id);
  const frames = item.frames ?? [];
  const title = frames.length > 1 ? item.title + " · " + t.window + " " + (frames.indexOf(frame) + 1) : item.title;
  const label = frame.maximized ? t.restore : t.maximize;
  return h("header", {
    key: frame.id, class: "obs-title",
    onPointerdown: (event: PointerEvent) => wm.gesture(event, frame.id),
    onDblclick: (e: MouseEvent) => { if (!(e.target as Element).closest("button")) maximize(); },
  }, [
    badge(item), h("strong", title),
    h("button", { "aria-label": t.newWindow, title: t.newWindow, disabled: !writable,
      onClick: () => send({ action: "newWindow", target: item.app!.id }) }, [icon("newWindow")]),
    h("button", { "aria-label": t.minimize, title: t.minimize, onClick: () => wm.minimize(frame.id) },
      [icon("minimize")]),
    h("button", { "aria-label": label, title: label, onClick: maximize },
      [icon(frame.maximized ? "restore" : "maximize")]),
    h("button", { "aria-label": t.closeWindow, title: t.keep, disabled: !writable, onClick: () => send({ action: "close", target: frame.id }) },
      [icon("close")]),
  ]);
}

/** 外框以窗口为键，内容由桌面保管，关闭或合并外框不会卸载内容。 */
export function application(item: Entry, win: DesktopWindow, wm: Windows, selected: Map<string, string>,
  send: Send, writable: boolean, loanControl: VNode | null) {
  const frame = wm.lookup(win.id);
  if (!frame) return null;
  const hidden = frame.minimized;
  return h("section", {
    key: win.id, class: ["obs-window", { maximized: frame.maximized, front: frame.id === wm.front.value }],
    "aria-label": item.title, hidden, inert: hidden, tabindex: -1,
    style: geometry(frame), "data-window": frame.id,
    onPointerdownCapture: () => wm.raise(frame.id),
    onFocusin: () => { if (!hidden) wm.raise(frame.id); },
  }, [
    titlebar(item, frame, wm, send, writable),
    !win.single && tabBar(item.app!, win, selected, send, writable, loanControl),
    h("div", { class: ["obs-panes", { paired: !!win.guest }] }, [
      h("div", { class: "obs-content", id: "obs-slot-" + win.id },
        win.tabs.length ? [] : [h("p", { class: "obs-empty" }, t.emptyWindow)]),
      win.guest && h("aside", { class: "obs-content", "aria-label": t.guest, id: "obs-guest-" + win.id }),
    ]),
    !frame.maximized && h("div", { class: "obs-grip",
      onPointerdown: (event: PointerEvent) => wm.gesture(event, frame.id, true) }),
  ]);
}
