import { h, reactive, watch, type Ref, type VNode } from "vue";
import { t } from "./locale.ts";
import type { Content, DesktopWindow, Instance, Operation } from "./topology.ts";

type Send = (operation: Operation) => void;

/** 标签选择只影响本机显示。新移入的内容优先，其他窗口保留选择。 */
export function useTabs(apps: Readonly<Ref<readonly Instance[]>>) {
  const selected = reactive(new Map<string, string>());
  watch(apps, (current, previous) => {
    const old = new Map(previous.flatMap(app => app.windows.map(w => [w.id, w] as const)));
    for (const app of current) {
      for (const win of app.windows) {
        const existing = new Set(old.get(win.id)?.tabs.map(tab => tab.id));
        const active = win.tabs.find(tab => !existing.has(tab.id))
          ?? win.tabs.find(tab => tab.id === selected.get(win.id)) ?? win.tabs[0];
        if (active) selected.set(win.id, active.id);
        else selected.delete(win.id);
        old.delete(win.id);
      }
    }
    for (const id of old.keys()) selected.delete(id);
  });
  return selected;
}

function label(tab: Content, labels: ReadonlyMap<string, string>) {
  return labels.get(tab.id) ?? t.tab + " " + tab.number;
}

function takeTab(app: Instance, win: DesktopWindow, send: Send, disabled: boolean, labels: ReadonlyMap<string, string>) {
  const candidates = app.contents.filter(c => !c.loan && c.source?.parent !== win.id);
  if (!candidates.length) return null;
  const destination = { parent: win.id, slot: "tabs" } as const;
  return h("select", {
    "aria-label": t.move, disabled, value: "",
    onChange(event: Event) {
      const control = event.target as HTMLSelectElement;
      const tab = candidates.find(c => c.id === control.value);
      control.value = "";
      if (tab) send({ action: "move", target: tab.id, source: tab.source, destination, before: null });
    },
  }, [h("option", { value: "", disabled: true }, t.move),
    ...candidates.map(tab => h("option", { key: tab.id, value: tab.id },
      label(tab, labels) + (tab.source ? "" : " · " + t.parked)))]);
}

export function tabBar(app: Instance, win: DesktopWindow, selected: Map<string, string>, send: Send, writable: boolean,
  loanControl: VNode | null, labels: ReadonlyMap<string, string>) {
  const index = win.tabs.findIndex(tab => tab.id === selected.get(win.id));
  const active = win.tabs[index];
  const before = win.tabs[index - 1];
  const source = { parent: win.id, slot: "tabs" } as const;
  function button(name: string, text: string, operation: Operation) {
    return h("button", { title: name, "aria-label": name, disabled: !writable, onClick: () => send(operation) }, text);
  }
  return h("div", { class: "obs-tabs" }, [
    h("div", win.tabs.map(tab => h("button", {
      key: tab.id, "aria-pressed": tab.id === active?.id,
      onClick: () => selected.set(win.id, tab.id),
    }, label(tab, labels)))),
    button(t.newTab, "+", { action: "newTab", target: win.id }),
    active && before && button(t.left, "←", {
      action: "move", target: active.id, source, destination: source, before: before.id,
    }),
    active && button(t.split, "↗", { action: "split", target: active.id, source }),
    takeTab(app, win, send, !writable, labels),
    loanControl,
  ]);
}
