import { computed } from "vue";
import { language, t } from "./locale.ts";
import { preferences, type PublishedNode } from "./protocol.ts";
import type { Frame } from "./windows.ts";
import type { DesktopSnapshot, Instance } from "./topology.ts";

export interface Entry {
  readonly key: string;
  readonly title: string;
  readonly node?: PublishedNode;
  readonly app?: Instance;
  readonly frames?: readonly Frame[];
  readonly frame?: Frame;
}

export interface Actions {
  open(item: Entry): void;
  exit(item: Entry): void;
  toggle(item: Entry): void;
  disabled(item: Entry): boolean;
  canExit(item: Entry): boolean;
}

/** 从同一目录、应用列表和本地布局构造只读入口，不从下载地址推断组件身份。 */
export function useEntries(current: () => DesktopSnapshot | undefined, lookup: (id: string) => Frame | undefined) {
  return computed(() => {
    const snapshot = current();
    const roots = snapshot?.nodes.filter(node => !node.parent) ?? [];
    const apps = new Map(snapshot?.apps.map(app => [app.entry, app]));
    const items: Entry[] = roots.map(node => {
      const application = snapshot?.applications.get(node.publication);
      const title = (language === "en" && application?.titleEn) || application?.title;
      return {
        key: node.publication, node,
        title: title ?? node.component.charAt(0).toUpperCase() + node.component.slice(1),
      };
    });
    if (snapshot) items.push(...snapshot.programs);
    items.push({ key: preferences, title: t.settings });
    return items.map(item => {
      const app = apps.get(item.key);
      const frames = app?.windows.map(w => lookup(w.id)).filter((f): f is Frame => !!f) ?? [];
      const frame = [...frames].sort((a, b) => Number(a.minimized) - Number(b.minimized) || b.z - a.z)[0];
      return { ...item, app, frame, frames };
    });
  });
}
