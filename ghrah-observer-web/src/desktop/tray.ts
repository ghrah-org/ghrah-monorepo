import { h, onMounted, onUnmounted, ref } from "vue";
import { icon } from "./art.ts";
import { language, t } from "./locale.ts";
import type { Entry, Actions } from "./entries.ts";
import { badge } from "./badge.ts";

function state(item: Entry) {
  const session = item.app?.session;
  if (session?.exit) return t[session.exit];
  if (session && session.phase !== "running") return t[session.phase];
  return !item.frame ? t.background : item.frame.minimized ? t.minimized : t.opened;
}

export function useTray(actions: Actions, dismiss: () => void) {
  const clock = ref(new Date());
  let timer: number;
  onMounted(() => {
    timer = window.setInterval(() => { clock.value = new Date(); }, 10000);
  });
  onUnmounted(() => clearInterval(timer));
  function tray(running: Entry[]) {
    return h("section", { class: "obs-popup obs-tray", id: "obs-tray", "aria-label": t.tray }, [
      h("strong", t.running),
      !running.length && h("p", t.empty),
      ...running.map(item => h("div", { key: item.key }, [
        h("button", { onClick() { dismiss(); actions.open(item); }, disabled: actions.disabled(item) }, [
          badge(item), h("span", [item.title, h("small", state(item))]),
        ]),
        item.frames && item.frames.length > 1 && h("select", {
          "aria-label": item.title + " · " + t.window, value: "",
          onChange(event: Event) {
            const frame = item.frames?.find(f => f.id === (event.target as HTMLSelectElement).value);
            if (frame) { dismiss(); actions.open({ ...item, frame }); }
          },
        }, [h("option", { disabled: true, value: "" }, item.frames.length + " · " + t.window),
          ...item.frames.map((f, i) => h("option", { key: f.id, value: f.id },
            (item.app?.session?.windows.get(f.id)?.title || t.window + " " + (i + 1)) + (f.minimized ? " · " + t.minimized : "")))]),
        h("button", { title: t.exit + item.title, "aria-label": t.exit + item.title,
          disabled: !actions.canExit(item), onClick: () => actions.exit(item) }, [icon("exit")]),
      ])),
    ]);
  }

  function bar(entries: Entry[], title: string, connected: boolean, expanded: boolean, toggle: (e: MouseEvent) => void) {
    const running = entries.filter(item => item.app);
    return h("header", { class: "obs-bar" }, [
      icon("logo"), h("strong", "Observer"), h("span", title),
      h("i", { class: { connected }, title: connected ? t.connected : t.offline }),
      h("button", { "aria-label": t.tray, "aria-controls": "obs-tray",
        "aria-expanded": expanded, onClick: toggle },
      [icon("tray"), String(running.length)]),
      h("time", clock.value.toLocaleString(language, { month: "short", day: "numeric",
        hour: "2-digit", minute: "2-digit", hour12: false })),
      expanded && tray(running),
    ]);
  }

  return bar;
}
