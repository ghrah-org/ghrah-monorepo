import { computed, defineComponent, Fragment, h, Teleport, watch } from "vue";
import { createHost } from "../host.ts";
import { useViews } from "../views.ts";
import { useControls } from "./controls.ts";
import { useEntries, type Entry } from "./entries.ts";
import { application } from "./frame.ts";
import { language, t } from "./locale.ts";
import { usePreferences } from "./preferences.ts";
import { activeNodes } from "./protocol.ts";
import { useSession } from "./session.ts";
import { useWindows } from "./windows.ts";
import { useTabs } from "./tabs.ts";

type Session = ReturnType<typeof useSession>;

function statusMessage(session: Session) {
  const status = session.status.value;
  const notice = session.notice.value;
  if (status === "connected" && !notice) return null;
  const text = notice ? t[notice.action] + " · " + t[notice.error]
    : status === "connecting" ? t.connecting : status === "invalid" ? t.invalid : t.disconnected;
  return h("div", { class: "obs-notice", role: "status" }, [
    text,
    status === "connected" && h("button", { onClick: session.dismiss }, t.dismiss),
    status !== "connected" && status !== "connecting" && h("button", { onClick: session.connect }, t.newDesktop),
  ]);
}

function useContent(session: Session) {
  const base = createHost(session.api);
  const views = useViews(base, (node, retry) => retry
    ? h("div", { class: "obs-error", role: "alert" }, [
      t.loadFailed(node.id), h("button", { onClick: retry }, t.retry),
    ])
    : h("div", { role: "status" }, t.loading));
  watch(session.snapshot, snapshot => views.update(snapshot ? activeNodes(snapshot) : []),
    { immediate: true, flush: "sync" });
  // 移动外框或更新时钟时，应用的渲染依赖保持独立。
  return defineComponent({
    props: {
      entry: { type: String, required: true },
      contentId: { type: String, required: true },
    },
    setup(props) {
      const host = Object.freeze({ ...base, contentId: props.contentId });
      return () => {
        const node = session.snapshot.value?.nodes.find(n => n.publication === props.entry);
        return node ? views.render(node, undefined, host) : null;
      };
    },
  });
}

function useDesktop() {
  const session = useSession(() => window.confirm(t.restart));
  const apps = computed(() => session.snapshot.value?.apps ?? []);
  const windows = computed(() => session.snapshot.value?.windows ?? []);
  const wm = useWindows(windows);
  const selected = useTabs(apps);
  const entries = useEntries(() => session.snapshot.value, wm.lookup);
  function open(item: Entry) {
    if (item.frame) {
      wm.raise(item.frame.id);
      wm.focus(item.frame);
    } else if (item.app) session.send({ action: "show", target: item.app.id });
    else session.send({ action: "launch", target: item.key });
  }
  const controls = useControls({
    open,
    canExit: () => session.writable.value,
    disabled: item => !item.frame && !session.writable.value,
    toggle(item) {
      if (item.frame && wm.front.value === item.frame.id) wm.minimize(item.frame.id);
      else open(item);
    },
    exit(item) {
      if (!item.app || !session.writable.value) return;
      if (window.confirm(t.confirmExit(item.title))) {
        session.send({ action: "exit", target: item.app.id });
      }
    },
  });
  return { session, wm, entries, controls, selected, windows };
}

export const Desktop = defineComponent({
  setup() {
    const { session, wm, entries, controls, selected, windows } = useDesktop();
    const settings = usePreferences();
    const Content = useContent(session);
    return () => {
      const list = entries.value;
      const byEntry = new Map(list.map(item => [item.key, item]));
      const active = list.find(item => item.frame && item.frame.id === wm.front.value);
      const connected = session.status.value === "connected";
      return h("main", { lang: language, class: ["obs-desktop", { compact: settings.compact.value }] }, [
        settings.background.value,
        controls.bar(list, active?.title ?? t.desktop, connected),
        h("div", { class: "obs-stage", ref: wm.stage }, [
          settings.shortcuts.value && h("nav", { class: "obs-shortcuts", "aria-label": t.shortcuts },
            list.map(controls.shortcut)),
          h("div", { id: "obs-parked", hidden: true, inert: true }),
          // 先更新所有窗口目标，再移动独立内容。移入新窗和归还时复用同一份组件状态。
          h(Fragment, windows.value.map(win =>
            application(byEntry.get(win.entry)!, win, wm, selected, session.send, session.writable.value))),
          h(Fragment, list.flatMap(item => item.app?.contents.map(tab => {
            const parent = tab.source?.parent;
            const hidden = !parent || selected.get(parent) !== tab.id;
            return h(Teleport, { key: tab.id, to: parent ? "#obs-slot-" + parent : "#obs-parked" }, [
              h("div", { class: "obs-view", "data-content": tab.id, hidden, inert: hidden },
                [item.node ? h(Content, { entry: item.key, contentId: tab.id }) : settings.render()]),
            ]);
          }) ?? [])),
        ]),
        controls.dock(list, wm.front.value),
        controls.launcher(list),
        statusMessage(session),
      ]);
    };
  },
});
