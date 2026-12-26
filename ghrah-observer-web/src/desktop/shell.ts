import { computed, defineComponent, Fragment, h, reactive, Teleport, watch } from "vue";
import { createHost } from "../host.ts";
import { useViews } from "../views.ts";
import { useControls } from "./controls.ts";
import { useEntries, type Entry } from "./entries.ts";
import { application } from "./frame.ts";
import { language, t } from "./locale.ts";
import { usePreferences } from "./preferences.ts";
import { TextEditor } from "./editor.ts";
import { useLoans } from "./loans.ts";
import type { ObserverOffer } from "../host-contract.ts";
import { activeNodes, editor } from "./protocol.ts";
import { waiting } from "./native.ts";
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
    status === "invalid" && notice ? t.protocolError + " · " + text : text,
    status === "connected" && h("button", { onClick: session.dismiss }, t.dismiss),
    status !== "connected" && status !== "connecting" && h("button", { onClick: session.connect }, t.newDesktop),
  ]);
}

function useContent(session: Session, loans: ReturnType<typeof useLoans>, selected: Map<string, string>) {
  const base = createHost(session.api);
  const views = useViews(base, t);
  watch(session.snapshot, snapshot => views.update(snapshot ? activeNodes(snapshot) : [], snapshot?.desktop,
    new Set(snapshot?.apps.flatMap(app => app.contents.map(content => content.id)))),
    { immediate: true, flush: "sync" });
  // 移动外框或更新时钟时，应用的渲染依赖保持独立。
  return defineComponent({
    props: {
      entry: { type: String, required: true },
      contentId: { type: String, required: true },
    },
    setup(props) {
      const containingWindow = () => session.snapshot.value?.windows.find(win =>
        win.tabs.some(tab => tab.id === props.contentId));
      const host = Object.freeze({
        ...base, contentId: props.contentId,
        get borrowed() {
          return session.snapshot.value?.windows.some(win => win.guest?.surface === props.contentId);
        },
        get hosting() {
          return !!containingWindow()?.guest;
        },
        quote(text: string) {
          const win = containingWindow();
          if (!win?.guest) return false;
          const accept = loans.quote(win.guest, props.contentId, () => selected.get(win.id));
          return accept ? accept(text) : false;
        },
        offer: (value: ObserverOffer) => loans.offer(props.contentId, value),
      });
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
    } else if (item.app) {
      if (!item.app.native) session.send({ action: "show", target: item.app.id });
    } else session.send({ action: "launch", target: item.key });
  }
  const controls = useControls({
    open,
    canExit: item => session.writable.value && !waiting(item.app?.session?.exit),
    disabled: item => !item.frame && (!!item.app?.native || !session.writable.value),
    toggle(item) {
      if (item.frame && wm.front.value === item.frame.id) wm.minimize(item.frame.id);
      else open(item);
    },
    exit(item) {
      if (!item.app || !session.writable.value) return;
      const confirmation = !item.app.native ? t.confirmExit : item.node ? t.requestExit : t.discard;
      if (window.confirm(confirmation(item.title))) {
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
    const loans = useLoans(session);
    const Content = useContent(session, loans, selected);
    const labels = reactive(new Map<string, string>());
    return () => {
      const list = entries.value;
      const byWindow = new Map(windows.value.map(win => [win.id, win]));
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
            application(byEntry.get(win.entry)!, win, wm, selected, session.send, session.writable.value,
              !win.single && ((win.entry === editor && session.snapshot.value?.lenders.length) || (session.snapshot.value?.hosts ?? []).includes(win.entry))
                ? loans.toolbar(win) : null, labels))),
          h(Fragment, list.flatMap(item => item.app?.contents.map(tab => {
            const parent = tab.source?.parent;
            const guest = parent ? byWindow.get(parent)?.guest : undefined;
            const unavailable = !!tab.loan && !loans.recipient(tab.loan);
            const hidden = tab.loan ? unavailable : !parent || selected.get(parent) !== tab.id;
            const to = tab.loan ? "#obs-guest-" + tab.loan.destination.parent
              : parent ? "#obs-slot-" + parent : "#obs-parked";
            const view = item.node ? h(Content, { entry: item.key, contentId: tab.id })
              : item.key === editor ? h(TextEditor, {
                label: (name?: string) => {
                  if (name) labels.set(tab.id, name);
                  else labels.delete(tab.id);
                },
                binding: guest?.binding, disabled: !session.writable.value,
                quote: guest ? loans.quote(guest, tab.id, () => selected.get(guest.destination.parent)) : undefined,
              }) : settings.render();
            return h(Teleport, { key: tab.id, to }, [
              unavailable && h("p", { class: "obs-empty", role: "status" }, t.withdrawn),
              h("div", { class: "obs-view", "data-content": tab.id, hidden, inert: hidden },
                [view]),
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
